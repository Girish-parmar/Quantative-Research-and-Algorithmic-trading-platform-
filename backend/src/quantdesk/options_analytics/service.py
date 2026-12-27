"""Stores open interest and reads it with prices and quotes. Monday's value is used from Tuesday on."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Session, Timeframe, TradingCalendar
from quantdesk.history.errors import NoHistoryError
from quantdesk.history.models import Adjustment, Series
from quantdesk.history.ports import HistoryReader
from quantdesk.instruments.models import Instrument, Right
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.options_analytics.buildup import BuildUpInput, true_build_up
from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.options_analytics.models import (
    Choices,
    ContractDay,
    DayTotals,
    Holding,
    OpenInterestDay,
    OptionsReport,
    Position,
)
from quantdesk.options_analytics.pcr import Ratios, put_call_ratios
from quantdesk.options_analytics.repository import OpenInterestRepository
from quantdesk.options_analytics.signals import combine, overlap
from quantdesk.options_analytics.unwinding import UnwindingInput, watch
from quantdesk.volatility.models import DayVolatility, Detail, Measure, Quality
from quantdesk.volatility.percentile import WINDOW, place
from quantdesk.volatility.ports import CompanyEvents, VolatilityReader

_NEW_YORK = ZoneInfo("America/New_York")
_LOOK_BACK = timedelta(days=400)
_MAX_BEHIND = 1
_VOLATILITY_DAYS = 20
_RATIOS = ("ratio_interest", "ratio_volume", "ratio_modified")


def _date(session: Session) -> date:
    return session.opens.astimezone(_NEW_YORK).date()


@dataclass(frozen=True, slots=True)
class _Prices:
    before: float | None = None
    now: float | None = None
    daily_volatility: float | None = None
    available_at: datetime | None = None

    @property
    def change(self) -> float | None:
        return self.now / self.before - 1 if self.now is not None and self.before else None


@dataclass(frozen=True, slots=True)
class _Facts:
    """Everything one report needs, for one data day and the trading day before."""

    as_of: datetime
    day: date
    late: bool
    source: str
    known_at: datetime
    chain: tuple[Instrument, ...]
    """Contracts that are still open after the day, without adjusted ones."""
    new_since: datetime
    before: dict[UUID, ContractDay]
    now: dict[UUID, ContractDay]
    quotes_before: DayVolatility | None
    quotes_now: DayVolatility | None
    prices: _Prices
    totals: list[DayTotals]
    problems: tuple[str, ...]
    sessions_left: dict[date, int]

    def interest_before(self, option: Instrument) -> int | None:
        """A contract that was listed since then had no open interest."""
        found = self.before.get(option.id)
        if found is None and option.valid_from > self.new_since:
            return 0
        return found.open_interest if found else None

    def interest_now(self, option: Instrument) -> int | None:
        found = self.now.get(option.id)
        return found.open_interest if found else None


class OptionsAnalyticsService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        calendar: TradingCalendar,
        instruments: InstrumentReader,
        history: HistoryReader,
        volatility: VolatilityReader,
        events: CompanyEvents,
    ) -> None:
        self._database = database
        self._clock = clock
        self._calendar = calendar
        self._instruments = instruments
        self._history = history
        self._volatility = volatility
        self._events = events

    # ---- open interest ----

    async def record(self, item: OpenInterestDay) -> DayTotals:
        """Keep one day, with its put-call ratios. The same message twice counts once."""
        session = self._calendar.session(item.day)
        if session is None:
            raise AnalyticsError("There was no trading on this day.")
        if item.available_at.astimezone(_NEW_YORK).date() <= item.day:
            raise AnalyticsError("Open interest of a day is published after that day.")
        if item.available_at > self._clock.now():
            raise AnalyticsError("The future is not known yet.")
        chain = await self._instruments.chain(item.underlying_id, session.closes, include_adjusted=True)
        options = {option.id: option for option in chain.contracts}
        unknown = [str(c.option_id) for c in item.contracts if c.option_id not in options]
        if unknown:
            raise AnalyticsError(
                f"These options do not belong to it, or have expired: {', '.join(unknown[:5])}."
            )
        quotes = await self._volatility.day(item.underlying_id, item.day, as_of=item.available_at)
        totals = _totals(item, options, quotes)
        contracts = {contract.option_id: contract for contract in item.contracts}
        async with self._database.transaction() as session_:
            repository = OpenInterestRepository(session_)
            await repository.lock(item.underlying_id)
            known = await repository.contracts(item.underlying_id, item.day, item.available_at)
            if known is None or known[0] != item.available_at:
                await repository.add(item.underlying_id, totals, item.contracts)
            elif known[1] != contracts:
                raise AnalyticsError(
                    "Other numbers were already saved for this moment.",
                    action="Give the correction a later time.",
                )
        return totals

    # ---- the report ----

    async def report(
        self,
        underlying_id: UUID,
        source: str,
        adjustment: Adjustment,
        *,
        as_of: datetime,
        choices: Choices | None = None,
    ) -> OptionsReport:
        """`source` and `adjustment` choose the daily prices."""
        if as_of > self._clock.now():
            raise AnalyticsError("The future is not known yet.")
        choices = choices or Choices()
        await self._instruments.get(underlying_id, as_of)
        sessions = [s for s in self._calendar.sessions(as_of - _LOOK_BACK, as_of) if s.closes <= as_of]
        first, last = _date(sessions[0]), _date(sessions[-1])
        async with self._database.transaction() as session:
            totals = await OpenInterestRepository(session).totals(underlying_id, first, last, as_of)
        if not totals:
            return _empty(underlying_id, as_of, "there is no open interest yet")
        index = next(i for i, s in enumerate(sessions) if _date(s) == totals[-1].day)
        if len(sessions) - 1 - index > _MAX_BEHIND:
            return _empty(
                underlying_id, as_of, f"the open interest is old; the newest is of {totals[-1].day}"
            )
        series = Series(underlying_id, Timeframe.D1, source, adjustment)
        facts = await self._facts(series, sessions, index, totals, as_of)
        calls, puts = (_build_up(facts, right, choices) for right in (Right.CALL, Right.PUT))
        trigger = _unwinding(facts, choices)
        ratios = {name: _ratio(facts, name) for name in _RATIOS}
        histories = {
            name: {t.day: v for t in totals if (v := getattr(t, name)) is not None} for name in _RATIOS
        }
        together = {f"{one} ~ {two}": link for (one, two), link in overlap(histories).items()}
        combined = combine([calls, puts, trigger])
        return OptionsReport(
            underlying_id,
            calls,
            puts,
            ratios["ratio_interest"],
            ratios["ratio_volume"],
            ratios["ratio_modified"],
            trigger,
            combined,
            together,
        )

    async def _facts(
        self,
        series: Series,
        sessions: Sequence[Session],
        index: int,
        totals: list[DayTotals],
        as_of: datetime,
    ) -> _Facts:
        share, today, yesterday = series.instrument_id, sessions[index], sessions[index - 1]
        chain = await self._instruments.chain(share, today.closes, include_adjusted=True)
        day = _date(today)
        open_ = tuple(o for o in chain.contracts if not o.adjusted and o.expiry and o.expiry > day)
        async with self._database.transaction() as session:
            repository = OpenInterestRepository(session)
            before = await repository.contracts(share, _date(yesterday), as_of)
            now = await repository.contracts(share, day, as_of)
        splits = await self._events.splits(share, sessions[0].opens, today.closes, as_of=as_of)
        problems = ["there was a split"] if day in splits else []
        if any(o.adjusted and o.valid_from > yesterday.closes for o in chain.contracts):
            problems.append("a contract was adjusted")
        horizon = max((o.expiry for o in open_ if o.expiry), default=day)
        ahead = self._calendar.sessions(today.closes, today.closes + (horizon - day + timedelta(days=1)))
        days = [_date(s) for s in ahead if s.opens > today.closes]
        expiries = {o.expiry for o in open_ if o.expiry}
        return _Facts(
            as_of=as_of,
            day=day,
            late=index != len(sessions) - 1,
            source=f"open interest of {totals[-1].source}; daily prices of {series.source}",
            known_at=max(now[0] if now else totals[-1].available_at, before[0] if before else today.closes),
            chain=open_,
            new_since=yesterday.closes,
            before=before[1] if before else {},
            now=now[1] if now else {},
            quotes_before=await self._volatility.day(share, _date(yesterday), as_of=as_of),
            quotes_now=await self._volatility.day(share, day, as_of=as_of),
            prices=await self._prices(series, sessions[: index + 1], splits, as_of),
            totals=totals,
            problems=tuple(problems),
            sessions_left={expiry: sum(d <= expiry for d in days) for expiry in expiries},
        )

    async def _prices(
        self, series: Series, sessions: Sequence[Session], splits: Sequence[date], as_of: datetime
    ) -> _Prices:
        """The last two closes, and the normal daily move of the 20 days before the last one."""
        used = sessions[-_VOLATILITY_DAYS - 2 :]
        try:
            found = await self._history.bars(series, used[0].opens, used[-1].closes, as_of=as_of)
        except NoHistoryError:
            return _Prices()
        closes = {bar.start: float(bar.close) for bar in found.bars if bar.close > 0}
        line = np.array([closes.get(session.opens, np.nan) for session in used])
        moves = np.diff(np.log(line))[:-1]
        if series.adjustment is Adjustment.RAW:
            moves = np.array([m for m, s in zip(moves, used[1:-1], strict=True) if _date(s) not in splits])
        complete = len(moves) >= _VOLATILITY_DAYS - 1 and bool(np.isfinite(moves).all())
        before, now = (None if np.isnan(price) else float(price) for price in line[-2:])
        return _Prices(
            before, now, float(moves.std(ddof=1)) if complete else None, found.bars[-1].available_at
        )


def _totals(
    item: OpenInterestDay, options: dict[UUID, Instrument], quotes: DayVolatility | None
) -> DayTotals:
    deltas = {c.option_id: c.delta for c in quotes.contracts} if quotes else {}
    holdings = []
    for contract in item.contracts:
        option = options[contract.option_id]
        if option.adjusted or option.expiry is None or option.expiry <= item.day:
            continue
        if option.strike is None or option.right is None:
            continue
        numbers = (contract.open_interest, contract.volume, deltas.get(option.id))
        holdings.append(Holding(option.expiry, option.strike, option.right, option.multiplier, *numbers))
    price = float(quotes.underlying_price) if quotes else None
    level = quotes.implied_volatility if quotes else None
    ratios: Ratios = put_call_ratios(holdings, item.day, price, level, Choices())
    found = dict(zip(_RATIOS, (ratios.interest, ratios.volume, ratios.modified), strict=True))
    return DayTotals(
        day=item.day,
        available_at=item.available_at,
        source=item.source,
        call_volume=_volume(holdings, Right.CALL),
        put_volume=_volume(holdings, Right.PUT),
        ratio_interest=ratios.interest.value,
        ratio_volume=ratios.volume.value,
        ratio_modified=ratios.modified.value,
        problems={name: ratio.reason for name, ratio in found.items() if ratio.reason},
    )


def _volume(holdings: Sequence[Holding], right: Right) -> int | None:
    found = [holding.volume for holding in holdings if holding.right is right]
    return None if not found or any(v is None for v in found) else sum(v or 0 for v in found)


def _empty(underlying_id: UUID, as_of: datetime, reason: str) -> OptionsReport:
    def nothing(name: str) -> Measure:
        return Measure.missing(name, as_of, reason)

    ratios = [nothing(name) for name in _RATIOS]
    sides = (nothing("build_up_calls"), nothing("build_up_puts"))
    return OptionsReport(
        underlying_id, *sides, ratios[0], ratios[1], ratios[2], nothing("unwinding"), nothing("combined")
    )


def _measure(
    facts: _Facts,
    name: str,
    value: float | None,
    signal: float | None,
    size: int,
    reason: str,
    **details: Detail,
) -> Measure:
    known = max(facts.known_at, facts.prices.available_at or facts.known_at)
    quality = Quality.NONE if value is None else Quality.LATE if facts.late else Quality.GOOD
    return Measure(
        name, value, signal, facts.as_of, known, facts.source, size, quality, facts.day, reason, details
    )


def _build_up(facts: _Facts, right: Right, choices: Choices) -> Measure:
    deltas = {c.option_id: c.delta for c in facts.quotes_before.contracts} if facts.quotes_before else {}
    side = [option for option in facts.chain if option.right is right]
    positions = []
    for option in side:
        if option.expiry is None or option.strike is None:
            continue
        today = facts.now.get(option.id)
        before = facts.interest_before(option)
        # A new contract has no delta of the day before. It then only counts in the plain total.
        numbers = (before, facts.interest_now(option), deltas.get(option.id), today.volume if today else None)
        positions.append(Position(option.expiry, option.strike, option.multiplier, *numbers))
    volume = "call_volume" if right is Right.CALL else "put_volume"
    past = [getattr(totals, volume) for totals in facts.totals if totals.day < facts.day]
    found = true_build_up(
        BuildUpInput(
            tuple(positions),
            facts.prices.change,
            facts.prices.daily_volatility,
            tuple(float(v) for v in past if v is not None),
            frozenset(option.expiry for option in side if option.expiry),
            facts.problems,
        ),
        choices,
    )
    return _measure(
        facts,
        "build_up_calls" if right is Right.CALL else "build_up_puts",
        found.interest_change,
        found.signal,
        len(positions),
        found.reason,
        reading=found.reading,
        score=found.score,
        price_change=facts.prices.change,
        daily_volatility=facts.prices.daily_volatility,
        risk_change=found.risk_change,
        **{f"check_{name}": "passed" if passed else "failed" for name, passed in found.checks.items()},
    )


def _ratio(facts: _Facts, name: str) -> Measure:
    """No direction is assumed. "Follow" and "fade" are two separate trials."""
    today = facts.totals[-1]
    value: float | None = getattr(today, name)
    past = [v for totals in facts.totals[:-1][-WINDOW:] if (v := getattr(totals, name)) is not None]
    if value is None:
        return _measure(facts, name, None, None, len(past), today.problems.get(name, "no value"))
    where = place(past, value)
    details: dict[str, Detail] = {
        field: getattr(where, field) if where else None
        for field in ("percentile", "rank", "lowest", "median", "highest")
    }
    reason = "its direction is not known; test follow and fade as two trials"
    return _measure(facts, name, value, None, len(past), reason, **details)


def _unwinding(facts: _Facts, choices: Choices) -> Measure:
    """For the nearest expiry that is not in its last days."""
    expiries = sorted(facts.sessions_left)
    usable = [expiry for expiry in expiries if facts.sessions_left[expiry] > choices.ignored_days]
    if not usable:
        return _measure(facts, "unwinding", None, None, 0, "every expiry is too close")
    expiry = usable[0]
    following = next((later for later in usable if later > expiry), None)

    def side(right: Right, when: str) -> dict[Decimal, int]:
        number = facts.interest_before if when == "before" else facts.interest_now
        found = {
            o.strike: number(o)
            for o in facts.chain
            if o.expiry == expiry and o.right is right and o.strike is not None
        }
        return {strike: count for strike, count in found.items() if count is not None}

    def change(right: Right) -> int | None:
        contracts = [o for o in facts.chain if o.expiry == following and o.right is right]
        pairs = [(facts.interest_before(o), facts.interest_now(o)) for o in contracts]
        if not pairs or any(None in pair for pair in pairs):
            return None
        return sum((now or 0) - (before or 0) for before, now in pairs)

    level = facts.quotes_now.implied_volatility if facts.quotes_now else None
    found = watch(
        UnwindingInput(
            facts.prices.before,
            facts.prices.now,
            level,
            facts.sessions_left[expiry],
            side(Right.CALL, "before"),
            side(Right.CALL, "now"),
            side(Right.PUT, "before"),
            side(Right.PUT, "now"),
            change(Right.CALL),
            change(Right.PUT),
        ),
        choices,
    )
    changes = [c for c in (found.call_change, found.put_change) if c is not None]
    return _measure(
        facts,
        "unwinding",
        min(changes) if changes else None,
        found.signal,
        len(changes),
        found.reason,
        reading=found.trigger,
        expiry=str(expiry),
        call_strike=float(found.call_strike) if found.call_strike else None,
        put_strike=float(found.put_strike) if found.put_strike else None,
        call_change=found.call_change,
        put_change=found.put_change,
        implied_volatility=level,
    )
