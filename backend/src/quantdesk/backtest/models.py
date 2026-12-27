"""A wish for a test, the past prices it may see, and its result."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.backtest.errors import BacktestError
from quantdesk.core.domain import Bar, Side, Timeframe, TradingCalendar
from quantdesk.history.models import Columns
from quantdesk.performance.models import DayValue, Metrics, TradeStats

_NEW_YORK = ZoneInfo("America/New_York")
_MONTH = 21
_OLDEST = timedelta(days=7)
"""The newest known day may be this old, so that a long weekend is no problem."""
SPREAD = Decimal("0.0005")
BORROW = Decimal("0.03")
_MOST_CASH, _MOST_COSTS, _MOST_SPREAD, _MOST_BORROW = (
    Decimal(10) ** 9,
    Decimal(10),
    Decimal("0.1"),
    Decimal(5),
)


def in_new_york(moment: datetime) -> date:
    return moment.astimezone(_NEW_YORK).date()


class Kind(StrEnum):
    EVENT = "event"
    """The whole loop of paper trading. Only this one can show that a strategy was tested."""
    FAST = "fast"
    """A first look, without stops, orders and costs."""


class State(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


ENDED = frozenset({State.DONE, State.FAILED, State.STOPPED})


@dataclass(frozen=True, slots=True)
class Setup:
    """Everything that decides the result, apart from the prices."""

    version_id: UUID
    values: Mapping[str, object]
    """For the parameters of the strategy. What is missing has the value from its document."""
    start: date
    end: date
    """Both days are part of the test."""
    cash: Decimal
    cost_multiple: Decimal = Decimal(1)
    """0 is free, 1 is what we expect, and 2 is twice as much: spread, size effect, fees and borrowing."""
    spread: Decimal = SPREAD
    """Between bid and ask, as a share of the price. Past prices do not show it (my choice)."""
    borrow_rate: Decimal = BORROW
    """For one year, for shares sold short. Past rates are not known (my choice)."""
    price_list: str = "alpaca"
    """Whose fees are counted."""
    kind: Kind = Kind.EVENT

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise BacktestError("The test ends before it starts.")
        if not 0 < self.cash <= _MOST_CASH:
            raise BacktestError("The cash must be above zero and at most one billion.")
        for name, value, most in (
            ("costs", self.cost_multiple, _MOST_COSTS),
            ("spread", self.spread, _MOST_SPREAD),
            ("rate to borrow", self.borrow_rate, _MOST_BORROW),
        ):
            if not value.is_finite() or not 0 <= value <= most:
                raise BacktestError(f"The {name} must be between 0 and {most}.")


class Daily(NamedTuple):
    """Of the last month before a day. None if it is not known."""

    volume: Decimal | None = None
    volatility: Decimal | None = None


class Past:
    """All prices of a test. It gives only what was known at the moment that is asked for."""

    def __init__(
        self, timeframe: Timeframe, bars: Mapping[UUID, tuple[Bar, ...]], calendar: TradingCalendar
    ) -> None:
        self.timeframe = timeframe
        self.bars = bars
        self._known_at = {key: _times(bar.available_at for bar in line) for key, line in bars.items()}
        self.columns = {key: _columns(line) for key, line in bars.items()}
        self._expected = self._ends(calendar)
        self._days = {key: _by_day(line) for key, line in bars.items()}
        self._daily: dict[tuple[UUID, date], Daily] = {}

    def _ends(self, calendar: TradingCalendar) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
        """When each bar should have ended, whether we have it or not."""
        found = [line for line in self.bars.values() if line]
        if not found:
            return np.array([], dtype=np.float64)
        first, last = min(line[0].start for line in found), max(line[-1].end for line in found)
        sessions = calendar.sessions(first, last)
        return _times(end for session in sessions for _, end in session.bar_times(self.timeframe))

    def known(self, instrument_id: UUID, as_of: datetime, count: int) -> Columns:
        """The last finished bars."""
        stop = int(np.searchsorted(self._known_at[instrument_id], as_of.timestamp(), side="right"))
        begin, all_of_it = max(stop - count, 0), self.columns[instrument_id]
        lines = (
            all_of_it.start,
            all_of_it.open,
            all_of_it.high,
            all_of_it.low,
            all_of_it.close,
            all_of_it.volume,
        )
        return Columns(*(line[begin:stop] for line in lines))

    def between(self, instrument_id: UUID, start: datetime, end: datetime) -> tuple[Bar, ...]:
        """Bars that begin in this time."""
        first, last = np.searchsorted(
            self.columns[instrument_id].start, [start.timestamp(), end.timestamp()], side="left"
        )
        return self.bars[instrument_id][int(first) : int(last)]

    def known_at(self, instrument_id: UUID) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
        """When each bar became known, in seconds since 1970."""
        return self._known_at[instrument_id]

    def behind(self, instrument_id: UUID, as_of: datetime) -> int:
        """How many finished bars are missing at the end."""
        known = self._known_at[instrument_id]
        stop = int(np.searchsorted(known, as_of.timestamp(), side="right"))
        newest = float(known[stop - 1]) if stop else 0.0
        first, last = np.searchsorted(self._expected, [newest, as_of.timestamp()], side="right")
        return int(last - first)

    def daily(self, instrument_id: UUID, as_of: datetime) -> Daily:
        """How much is traded on a normal day and how far the price moves, from the days before this one."""
        key = (instrument_id, in_new_york(as_of))
        if key not in self._daily:
            self._daily[key] = self._last_month(*key)
        return self._daily[key]

    def _last_month(self, instrument_id: UUID, today: date) -> Daily:
        days = self._days[instrument_id]
        stop = int(np.searchsorted(np.array([day.toordinal() for day, _, _ in days]), today.toordinal()))
        month = days[max(stop - _MONTH, 0) : stop]
        if len(month) < _MONTH or today - month[-1][0] > _OLDEST:
            return Daily()
        closes = np.array([float(close) for _, close, _ in month])
        volume = sum((amount for _, _, amount in month), Decimal(0)) / _MONTH
        return Daily(
            volume.to_integral_value(), Decimal(str(round(float(np.std(np.diff(np.log(closes)), ddof=1)), 6)))
        )


def _times(moments: Iterable[datetime]) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
    return np.array([moment.timestamp() for moment in moments], dtype=np.float64)


def _columns(bars: tuple[Bar, ...]) -> Columns:
    prices = [
        np.array([float(getattr(bar, name)) for bar in bars], dtype=np.float64)
        for name in ("open", "high", "low", "close", "volume")
    ]
    return Columns(_times(bar.start for bar in bars), *prices)


def _by_day(bars: tuple[Bar, ...]) -> list[tuple[date, Decimal, Decimal]]:
    """The close and the volume of each day."""
    found: dict[date, tuple[Decimal, Decimal]] = {}
    for one, after in pairwise((*bars, None)):
        if one is None or (after is not None and after.start < one.end):
            raise BacktestError("The prices are not in their order.")
        day = in_new_york(one.start)
        found[day] = (one.close, found.get(day, (one.close, Decimal(0)))[1] + one.volume)
    return [(day, close, volume) for day, (close, volume) in found.items()]


@dataclass(frozen=True, slots=True)
class FillLine:
    at: datetime
    bar_time: datetime | None
    """When the bar began that gave the signal. None for a stop, which follows the price itself."""
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    fees: Decimal
    purpose: str


@dataclass(frozen=True, slots=True)
class TradeLine:
    symbol: str
    side: Side
    opened_at: datetime
    closed_at: datetime | None
    result: Decimal | None
    """After fees. None while it is open."""
    paid: Decimal
    fees: Decimal


@dataclass(frozen=True, slots=True)
class Result:
    metrics: Metrics
    trades: TradeStats
    lines: tuple[TradeLine, ...]
    fills: tuple[FillLine, ...]
    days: tuple[DayValue, ...]
    """The value of the account after each day. The first one is the day before the test."""
    benchmark: Metrics
    """Buying the same instruments in equal parts on the first day and holding them, without costs."""
    benchmark_days: tuple[float, ...]
    orders: int
    refused: Mapping[str, int]
    """Why something did not happen, and how often."""
    fees: Decimal
    slippage: Decimal
    """What spread and size cost, against the middle price."""
    borrowing: Decimal
    data: Mapping[str, str]
    """The fingerprint of the prices of each symbol."""
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Asked[W, R]:
    """A wish that the research process fulfils later: a backtest, a check or a search."""

    id: UUID
    setup: W
    state: State
    progress: float
    """From 0 to 1."""
    problem: str
    code_version: str
    limits_hash: str
    """The owner's limits that were used. Other limits can give another result."""
    asked_by: UUID
    asked_at: datetime
    finished_at: datetime | None
    result: R | None


Backtest = Asked[Setup, Result]
