"""Made-up prices with known answers. They are the same on every run and never look like advice."""

import asyncio
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache

from quantdesk.core.domain import Session, Timeframe, TradingCalendar
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment, Fetched, RawBar
from quantdesk.instruments.models import Kind, Source

_CENT = Decimal("0.01")
_STEPS = 1000
_MINUTE, _DAY = timedelta(minutes=1), timedelta(days=1)
_WIDTH = 12
"""The variance of a random number between 0 and 1 is one twelfth."""


def synthetic_bars(
    sessions: Sequence[Session],
    timeframe: Timeframe,
    *,
    seed: int,
    first_price: Decimal,
    daily_change: Decimal = Decimal(0),
    noise: Decimal = Decimal("0.01"),
) -> list[RawBar]:
    """Without noise, each day ends `daily_change` above the day before. `noise` is about one day's move."""
    source = random.Random(seed)  # noqa: S311 - repeatable on purpose
    bars, level, price = [], first_price, first_price
    for session in sessions:
        times = session.bar_times(timeframe)
        share = noise / Decimal(len(times)).sqrt()
        for number, (start, end) in enumerate(times, 1):
            opens = price
            level *= 1 + share * source.randint(-_STEPS, _STEPS) / _STEPS
            price = level * (1 + daily_change * number / len(times))
            top = max(opens, price) * (1 + share * source.randint(0, _STEPS) / _STEPS / 4)
            bottom = min(opens, price) * (1 - share * source.randint(0, _STEPS) / _STEPS / 4)
            volume = Decimal(source.randint(1000, 9000))
            first, high, low, last = (value.quantize(_CENT) for value in (opens, top, bottom, price))
            bars.append(RawBar(start, end, first, high, low, last, volume))
        level = price
    return bars


@dataclass(frozen=True, slots=True)
class Sample:
    kind: Kind
    seed: str
    first_price: float
    noise: float
    """How far the price usually moves in one day, as a share of it."""
    echo: float = 0.0
    """The part of a day's change that comes again the next day. Real markets do not do this."""


SAMPLES = {
    "DEMO1": Sample(Kind.SHARE, "DEMO1", 100, 0.014),
    "DEMO2": Sample(Kind.SHARE, "DEMO2", 60, 0.008),
    "DEMO3": Sample(Kind.SHARE, "DEMO3", 150, 0.02),
    "DEMO4": Sample(Kind.ETF, "DEMO4", 200, 0.009),
    "DEMO5": Sample(Kind.SHARE, "DEMO5", 100, 0.007, echo=0.45),
}
"""Only DEMO5 has a pattern. It shows what passing the checks looks like, and lets paper trading be tried.

No real US share has a digit in its symbol, so nobody can take them for one."""

_FIRST_DAY = date(2020, 1, 2)
_ABOUT_THIS_PROGRAM = b"Made-up prices, calculated by quantdesk.history.providers.synthetic, version 1"

type _Minute = tuple[datetime, float, float, float, float, int]


class SampleHistory:
    """A market that does not exist. Any period gives the same prices again, in the future too.

    Each step is random. Except in DEMO5 it does not depend on the steps before, so a strategy can only
    win by luck.
    """

    adjustment = Adjustment.SPLIT
    """There are no splits here, so the prices are right without a correction."""
    symbols = Source.OWN

    def __init__(self, calendar: TradingCalendar) -> None:
        self._calendar = calendar
        self._days: dict[str, dict[date, tuple[float, float]]] = {}
        self._minutes = lru_cache(maxsize=64)(self._minutes_of)

    def first_day(self, kind: Kind) -> date:
        return _FIRST_DAY

    def newest(self, now: datetime) -> datetime:
        return now

    async def fetch(
        self, symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched:
        if symbol not in SAMPLES:
            raise HistoryError(f"Made-up prices exist only for {', '.join(SAMPLES)}.")
        bars = await asyncio.to_thread(self._bars, symbol, timeframe, start, end)
        return Fetched(tuple(bars), ((_ABOUT_THIS_PROGRAM, "txt"),))

    def _bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> list[RawBar]:
        bars = []
        sessions = [s for s in self._calendar.sessions(start - _DAY, end) if s.day >= _FIRST_DAY]
        if sessions:
            self._open_and_close(symbol, sessions[-1].day)  # counts all days at once
        for session in sessions:
            minutes = self._minutes(symbol, session)
            for first, last in session.bar_times(timeframe):
                if start <= first < end:
                    part = minutes[(first - session.opens) // _MINUTE : -((session.opens - last) // _MINUTE)]
                    bars.append(_joined(part, last))
        return bars

    def _minutes_of(self, symbol: str, session: Session) -> list[_Minute]:
        """A random walk that ends at the price that this day has to end with."""
        sample, source = SAMPLES[symbol], random.Random(f"{symbol} {session.day}")  # noqa: S311
        opens, closes = self._open_and_close(symbol, session.day)
        times = session.bar_times(Timeframe.M1)
        size = sample.noise * opens * (_WIDTH / len(times)) ** 0.5
        steps = [size * (source.random() - 0.5) for _ in times]
        too_much = (sum(steps) - (closes - opens)) / len(times)
        price, minutes = opens, []
        for (start, _), step in zip(times, steps, strict=True):
            before, price = price, price + step - too_much
            top = max(before, price) + size * source.random() / 4
            bottom = min(before, price) - size * source.random() / 4
            minutes.append((start, before, top, bottom, price, source.randint(5_000, 45_000)))
        return minutes

    def _open_and_close(self, symbol: str, day: date) -> tuple[float, float]:
        if day not in self._days.get(symbol, {}):
            self._days[symbol] = self._walk(symbol, day)
        return self._days[symbol][day]

    def _walk(self, symbol: str, last: date) -> dict[date, tuple[float, float]]:
        """Every day from the first one on."""
        sample = SAMPLES[symbol]
        source, price, days = random.Random(sample.seed), sample.first_price, {}  # noqa: S311
        change = 0.0
        first, end = (datetime.combine(day, time(), UTC) for day in (_FIRST_DAY, last))
        for session in self._calendar.sessions(first, end + _DAY):
            # Twelve random numbers together look like a normal distribution, on every computer the same.
            change = sample.echo * change + sample.noise * (sum(source.random() for _ in range(12)) - 6)
            before, price = price, price * (1 + change)
            days[session.day] = before, price
        return days


def _joined(minutes: Sequence[_Minute], end: datetime) -> RawBar:
    top, bottom = max(m[2] for m in minutes), min(m[3] for m in minutes)
    prices = (Decimal(value).quantize(_CENT) for value in (minutes[0][1], top, bottom, minutes[-1][4]))
    first, high, low, last = prices
    return RawBar(minutes[0][0], end, first, high, low, last, Decimal(sum(m[5] for m in minutes)))
