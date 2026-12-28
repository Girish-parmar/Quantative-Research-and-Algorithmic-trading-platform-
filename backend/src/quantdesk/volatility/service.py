"""Stores option quotes with their volatility, and compares it with what happened and may come."""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Session, Timeframe, TradingCalendar
from quantdesk.history.errors import NoHistoryError
from quantdesk.history.models import Adjustment, Series
from quantdesk.history.ports import HistoryReader
from quantdesk.indicators.models import COLUMNS, Array, Bars
from quantdesk.instruments.models import Instrument, Kind, Right
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.volatility import forecast
from quantdesk.volatility.errors import VolatilityError
from quantdesk.volatility.historical import TRADING_DAYS, daily_returns, daily_variances, yang_zhang
from quantdesk.volatility.models import (
    Choices,
    ContractVolatility,
    DayVolatility,
    Detail,
    Level,
    Measure,
    Quality,
    QuoteDay,
    VolatilityReport,
    read_risk,
)
from quantdesk.volatility.percentile import WINDOW, Place, place
from quantdesk.volatility.ports import CompanyEvents
from quantdesk.volatility.pricing import (
    Terms,
    american_delta,
    at_the_money,
    constant_maturity,
    implied_volatility,
)
from quantdesk.volatility.repository import VolatilityRepository

_NEW_YORK = ZoneInfo("America/New_York")
_TARGET_DAYS = 30
_LOOK_BACK = timedelta(days=365 * 6)
_AFTER_CLOSE = timedelta(minutes=15)  # options on some funds trade until 16:15
_CHANGE_DAYS, _CHANGE_HISTORY, _FEWEST_CHANGES = 5, 60, 40
_MAX_BEHIND = 1


class _Contracts(NamedTuple):
    options: list[Instrument]
    values: list[ContractVolatility]


@dataclass(frozen=True, slots=True)
class _Prices:
    """Daily bars in line with the trading days. A day without a bar has NaN."""

    bars: Bars
    available_at: datetime
    source: str
    problem: str = ""


class VolatilityService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        calendar: TradingCalendar,
        instruments: InstrumentReader,
        history: HistoryReader,
        events: CompanyEvents,
    ) -> None:
        self._database = database
        self._clock = clock
        self._calendar = calendar
        self._instruments = instruments
        self._history = history
        self._events = events

    # ---- option quotes ----

    async def record(self, day: QuoteDay) -> DayVolatility:
        """Work out and keep the volatility of one day. The same message twice counts once."""
        date_ = self._trading_day(day)
        options = await self._options(day)
        solved = await asyncio.to_thread(self._solve, day, options)
        level, problem = self._thirty_days(day, solved)
        fields = ("quoted_at", "available_at", "underlying_price", "rate", "dividend_yield", "source")
        item = DayVolatility(
            underlying_id=day.underlying_id,
            day=date_,
            **{name: getattr(day, name) for name in fields},
            implied_volatility=level,
            problem=problem,
            contracts=tuple(sorted(solved.values, key=lambda c: c.option_id)),
        )
        async with self._database.transaction() as session:
            repository = VolatilityRepository(session)
            await repository.lock(day.underlying_id)
            known = await repository.day(day.underlying_id, date_, day.available_at)
            if known is None or known.available_at != day.available_at:
                await repository.add(item)
                return item
        if known.contracts != item.contracts:
            raise VolatilityError(
                "Other quotes were already saved for this moment.", action="Give the correction a later time."
            )
        return known

    async def day(self, underlying_id: UUID, day: date, *, as_of: datetime) -> DayVolatility | None:
        async with self._database.transaction() as session:
            return await VolatilityRepository(session).day(underlying_id, day, as_of)

    async def levels(
        self, underlying_id: UUID, first: date, last: date, *, as_of: datetime
    ) -> dict[date, Level]:
        async with self._database.transaction() as session:
            return await VolatilityRepository(session).levels(underlying_id, first, last, as_of)

    async def history(
        self, underlying_id: UUID, *, days: int, as_of: datetime
    ) -> list[tuple[date, Level | None]]:
        """Every finished trading day. A day without a number stays empty, so that nobody draws a zero."""
        sessions = [
            s for s in self._calendar.sessions(as_of - timedelta(days=days), as_of) if s.closes <= as_of
        ]
        found = [s.opens.astimezone(_NEW_YORK).date() for s in sessions]
        if not found:
            return []
        levels = await self.levels(underlying_id, found[0], found[-1], as_of=as_of)
        return [(day, levels.get(day)) for day in found]

    async def versions(
        self, underlying_id: UUID, first: date, last: date, *, as_of: datetime
    ) -> list[tuple[date, Level]]:
        """Also the values that were corrected later, to know what was seen at each moment."""
        async with self._database.transaction() as session:
            return await VolatilityRepository(session).versions(underlying_id, first, last, as_of)

    def _trading_day(self, day: QuoteDay) -> date:
        found = day.quoted_at.astimezone(_NEW_YORK).date()
        session = self._calendar.session(found)
        if session is None or not session.opens <= day.quoted_at <= session.closes + _AFTER_CLOSE:
            raise VolatilityError("These quotes were made while the market was closed.")
        if day.available_at > self._clock.now():
            raise VolatilityError("The future is not known yet.")
        return found

    async def _options(self, day: QuoteDay) -> list[Instrument]:
        """The contracts, in the order of the quotes."""
        underlying = await self._instruments.get(day.underlying_id, day.quoted_at)
        if underlying.kind not in (Kind.SHARE, Kind.ETF):
            raise VolatilityError("Only options on shares and funds are supported.")
        chain = await self._instruments.chain(day.underlying_id, day.quoted_at, include_adjusted=True)
        known = {contract.id: contract for contract in chain.contracts}
        asked = [quote.option_id for quote in day.quotes]
        if not asked or len(set(asked)) != len(asked):
            raise VolatilityError("Send at least one quote, and each option once.")
        unknown = [str(option_id) for option_id in asked if option_id not in known]
        if unknown:
            raise VolatilityError(
                f"These options do not belong to it, or have expired: {', '.join(unknown[:5])}."
            )
        return [known[option_id] for option_id in asked]

    def _years(self, option: Instrument, moment: datetime) -> float:
        expiry = option.expiry or moment.date()
        session = self._calendar.session(expiry)
        ends = session.closes if session else datetime.combine(expiry, time(16), _NEW_YORK)
        return (ends - moment) / timedelta(days=365)

    def _solve(self, day: QuoteDay, options: list[Instrument]) -> _Contracts:
        count, nothing = len(options), np.nan
        terms = Terms(
            is_call=np.array([option.right is Right.CALL for option in options]),
            spot=np.full(count, float(day.underlying_price)),
            strike=np.array([float(option.strike or 0) for option in options]),
            # An adjusted contract delivers something unusual, so our formula does not fit it.
            years=np.array([nothing if o.adjusted else self._years(o, day.quoted_at) for o in options]),
            rate=np.full(count, day.rate),
            dividend_yield=np.full(count, day.dividend_yield),
        )
        bid, ask = (
            np.array([nothing if price is None else float(price) for price in side])
            for side in ([q.bid for q in day.quotes], [q.ask for q in day.quotes])
        )
        found = implied_volatility(terms, bid, ask)
        deltas = np.full(count, nothing)
        solved = np.flatnonzero(np.isfinite(found.values))
        if len(solved):
            deltas[solved] = american_delta(terms.pick(solved), found.values[solved])
        values = [
            ContractVolatility(
                quote.option_id,
                quote.bid,
                quote.ask,
                _or_none(found.values[index]),
                _or_none(deltas[index]),
                "the contract was adjusted" if options[index].adjusted else found.problems[index],
            )
            for index, quote in enumerate(day.quotes)
        ]
        return _Contracts(options, values)

    def _thirty_days(self, day: QuoteDay, solved: _Contracts) -> tuple[float | None, str]:
        """At the money, and for the next 30 days."""
        by_expiry: dict[float, list[tuple[float, float]]] = {}
        for option, value in zip(solved.options, solved.values, strict=True):
            if value.implied_volatility is not None:
                days = self._years(option, day.quoted_at) * 365
                by_expiry.setdefault(days, []).append((float(option.strike or 0), value.implied_volatility))
        spot = float(day.underlying_price)
        middles = {days: at_the_money(spot, strikes) for days, strikes in by_expiry.items()}
        level = constant_maturity({d: v for d, v in middles.items() if v is not None}, _TARGET_DAYS)
        return level, "" if level else "no good quotes near the price for expiries on both sides of 30 days"

    # ---- the report ----

    async def report(
        self,
        underlying_id: UUID,
        source: str,
        adjustment: Adjustment,
        *,
        as_of: datetime,
        choices: Choices | None = None,
    ) -> VolatilityReport:
        """`source` and `adjustment` choose the daily prices."""
        if as_of > self._clock.now():
            raise VolatilityError("The future is not known yet.")
        choices = choices or Choices()
        await self._instruments.get(underlying_id, as_of)
        sessions = [s for s in self._calendar.sessions(as_of - _LOOK_BACK, as_of) if s.closes <= as_of]
        days = [s.opens.astimezone(_NEW_YORK).date() for s in sessions]
        levels = await self.levels(underlying_id, days[0], days[-1], as_of=as_of)
        series = Series(underlying_id, Timeframe.D1, source, adjustment)
        prices = await self._prices(series, sessions, as_of)
        newest = _newest(np.array([_level(levels.get(day)) for day in days]))
        earnings: bool | None = None
        if newest is not None and newest >= _CHANGE_DAYS:
            start, end = sessions[newest - _CHANGE_DAYS].closes, sessions[newest].closes
            earnings = await self._events.had_earnings(underlying_id, start, end, as_of=as_of)
        work = _Work(underlying_id, as_of, days, levels, prices, earnings, choices)
        return await asyncio.to_thread(work.report)

    async def _prices(self, series: Series, sessions: Sequence[Session], as_of: datetime) -> _Prices:
        columns = np.full((len(COLUMNS), len(sessions)), np.nan)
        columns[0] = [session.opens.timestamp() for session in sessions]
        source = f"daily prices of {series.source} ({series.adjustment})"
        try:
            found = await self._history.bars(series, sessions[0].opens, as_of, as_of=as_of)
        except NoHistoryError:
            return _Prices(Bars(*columns), as_of, source, "there are no daily prices")
        places = {session.opens: index for index, session in enumerate(sessions)}
        used = [bar for bar in found.bars if bar.start in places]
        for bar in used:
            columns[1:, places[bar.start]] = [float(getattr(bar, name)) for name in COLUMNS[1:]]
        problem = ""
        if series.adjustment is Adjustment.RAW:
            splits = await self._events.splits(
                series.instrument_id, sessions[0].opens, sessions[-1].closes, as_of=as_of
            )
            for index, session in enumerate(sessions):
                if session.opens.astimezone(_NEW_YORK).date() in splits:
                    # The price before and after a split cannot be compared, so the days before are left out.
                    columns[1:, : index + 1] = np.nan
                    problem = f"there was a split on {session.opens:%Y-%m-%d}, and these prices ignore it"
        known = max((bar.available_at for bar in used), default=as_of)
        return _Prices(Bars(*columns), known, source, problem)


def _or_none(value: float) -> float | None:
    return float(value) if np.isfinite(value) else None


def _level(level: Level | None) -> float:
    return np.nan if level is None or level.value is None else level.value


def _newest(values: Array) -> int | None:
    """The last known value. None if it is too old to use."""
    known = np.flatnonzero(np.isfinite(values))
    if not len(known) or len(values) - 1 - known[-1] > _MAX_BEHIND:
        return None
    return int(known[-1])


@dataclass(frozen=True, slots=True)
class _Work:
    """The calculations of one report. No database here, so it can run beside other work."""

    underlying_id: UUID
    as_of: datetime
    days: list[date]
    levels: Mapping[date, Level]
    prices: _Prices
    earnings: bool | None
    choices: Choices

    def report(self) -> VolatilityReport:
        implied = np.array([_level(self.levels.get(day)) for day in self.days])
        variances, returns = daily_variances(self.prices.bars), daily_returns(self.prices.bars)
        place_, level = self._implied(implied)
        change = self._change(implied)
        rivals = forecast.compare(variances, returns, self.choices.horizon)
        ahead = self._forecast(variances, returns)
        return VolatilityReport(
            self.underlying_id,
            implied=level,
            change=change,
            historical=self._historical(),
            forecast=ahead,
            risk_premium=self._premium(implied, variances, change),
            place=place_,
            rivals=rivals,
        )

    def _measure(
        self, name: str, value: float, index: int, size: int, source: str, known: datetime, **details: Detail
    ) -> Measure:
        quality = Quality.GOOD if index == len(self.days) - 1 else Quality.LATE
        return Measure(
            name,
            float(value),
            None,
            self.as_of,
            known,
            source,
            size,
            quality,
            self.days[index],
            details=details,
        )

    def _missing(self, name: str, reason: str, source: str = "") -> Measure:
        return Measure.missing(name, self.as_of, reason, source)

    def _option_source(self, index: int) -> tuple[str, datetime]:
        level = self.levels[self.days[index]]
        return f"option quotes of {level.source}", level.available_at

    def _no_level(self) -> str:
        if not self.levels:
            return "there are no option quotes"
        newest = max(self.levels)
        if newest in self.days[-1 - _MAX_BEHIND :]:
            return "the quotes near the price are missing or bad"
        return f"the option quotes are old; the newest are of {newest}"

    def _implied(self, implied: Array) -> tuple[Place | None, Measure]:
        name, index = "implied_volatility", _newest(implied)
        if index is None:
            return None, self._missing(name, self._no_level())
        found = place(implied[:index].tolist(), implied[index])
        source, known = self._option_source(index)
        size = int(np.isfinite(implied[: index + 1])[-WINDOW - 1 :].sum())
        return found, self._measure(name, implied[index], index, size, source, known, days_ahead=_TARGET_DAYS)

    def _change(self, implied: Array) -> Measure:
        name, index = "implied_volatility_change", _newest(implied)
        if index is None:
            return self._missing(name, self._no_level())
        changes = np.full(len(implied), np.nan)
        changes[_CHANGE_DAYS:] = implied[_CHANGE_DAYS:] - implied[:-_CHANGE_DAYS]
        past = changes[max(index - _CHANGE_HISTORY, 0) : index]
        past = past[np.isfinite(past)]
        source, known = self._option_source(index)
        if not np.isfinite(changes[index]) or len(past) < _FEWEST_CHANGES or np.ptp(past) == 0:
            return self._missing(name, "too few past days with option quotes", source)
        usual = float(past.std(ddof=1))
        moved = float(changes[index])
        return self._measure(
            name, moved / usual, index, len(past), source, known, change=moved, usual_change=usual
        )

    def _no_price(self, index: int | None) -> str:
        if self.prices.problem:
            return self.prices.problem
        if index is None:
            return "the daily prices are old"
        return "some daily prices are missing"

    def _historical(self) -> Measure:
        name, window = "historical_volatility", self.choices.window
        index = _newest(self.prices.bars.close)
        value = yang_zhang(self.prices.bars, window)[index] if index is not None else np.nan
        if index is None or not np.isfinite(value):
            return self._missing(name, self._no_price(index), self.prices.source)
        return self._measure(name, value, index, window, self.prices.source, self.prices.available_at)

    def _forecast(self, variances: Array, returns: Array) -> Measure:
        name, horizon = "forecast_volatility", self.choices.horizon
        index = _newest(variances)
        until = 0 if index is None else index + 1
        found = {
            "har": forecast.har(variances[:until], horizon),
            "garch": forecast.garch(returns[:until], horizon),
            "last_month": forecast.last_month(variances[:until], horizon),
        }
        main = found["har"]
        if index is None or main is None:
            reason = self._no_price(index) if index is None or self.prices.problem else "too few daily prices"
            return self._missing(name, reason, self.prices.source)
        yearly = {model: None if v is None else _yearly(v) for model, v in found.items()}
        size = int(np.isfinite(variances[:until]).sum())
        return self._measure(
            name, _yearly(main), index, size, self.prices.source, self.prices.available_at, **yearly
        )

    def _premium(self, implied: Array, variances: Array, change: Measure) -> Measure:
        """Compared on the same day, and with its own past."""
        name, index = "risk_premium", _newest(implied)
        if index is None:
            return self._missing(name, self._no_level())
        first = max(index - WINDOW, 0)
        premiums = [self._gap(implied, variances, number) for number in range(first, index + 1)]
        today = premiums.pop()
        if not np.isfinite(today):
            return self._missing(name, "there is no forecast for this day", self.prices.source)
        option_source, known = self._option_source(index)
        source = f"{option_source}; {self.prices.source}"
        known = max(known, self.prices.available_at)
        where = place(premiums, today)
        details: dict[str, Detail] = {"percentile": where.percentile if where else None}
        size = where.count if where else int(np.isfinite(premiums).sum())
        if where is None or change.value is None:
            measure = self._measure(name, today, index, size, source, known, **details)
            return _with(measure, None, reason=change.reason or "too few past days to compare with")
        reading, signal = read_risk(where.percentile, change.value, self.earnings, self.choices)
        measure = self._measure(name, today, index, size, source, known, **details, reading=reading)
        return _with(measure, signal, reason="" if signal is not None else reading)

    def _gap(self, implied: Array, variances: Array, index: int) -> float:
        ahead = (
            forecast.har(variances[: index + 1], self.choices.horizon)
            if np.isfinite(implied[index])
            else None
        )
        return np.nan if ahead is None else float(implied[index] ** 2 - TRADING_DAYS * ahead)


def _with(measure: Measure, signal: float | None, reason: str) -> Measure:
    return replace(measure, signal=signal, reason=reason)


def _yearly(daily_variance: float) -> float:
    return float(np.sqrt(TRADING_DAYS * daily_variance))
