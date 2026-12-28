"""Builds bars from trades, with the same times as the bars of the past."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from quantdesk.core.domain import Bar, Timeframe, TradingCalendar
from quantdesk.livedata.models import Trade

LIVE_TIMEFRAMES = (Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.M30, Timeframe.H1)


type _Prices = tuple[Decimal, Decimal, Decimal, Decimal]


@dataclass
class _Open:
    """A bar that is still being built."""

    end: datetime
    first_at: datetime
    last_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class BarBuilder:
    """One instrument and one timeframe. A finished bar is final: a late trade is refused."""

    def __init__(self, instrument_id: UUID, timeframe: Timeframe, calendar: TradingCalendar) -> None:
        self._instrument_id = instrument_id
        self._timeframe = timeframe
        self._calendar = calendar
        self._open: dict[datetime, _Open] = {}
        self._closed_until: datetime | None = None

    def add_trade(self, trade: Trade) -> bool:
        """False if the trade belongs to no bar: outside regular hours, or too late."""
        price = trade.price
        return self._add(trade.traded_at, (price, price, price, price), trade.size)

    def add_bar(self, bar: Bar) -> bool:
        """Add a whole smaller bar."""
        return self._add(bar.start, (bar.open, bar.high, bar.low, bar.close), bar.volume)

    def _add(self, at: datetime, prices: _Prices, size: Decimal) -> bool:
        session = self._calendar.session(at.date())
        times = session.bar_at(at, self._timeframe) if session else None
        if times is None or (self._closed_until is not None and times[1] <= self._closed_until):
            return False
        first, high, low, last = prices
        bar = self._open.get(times[0])
        if bar is None:
            self._open[times[0]] = _Open(times[1], at, at, first, high, low, last, size)
            return True
        if at < bar.first_at:
            bar.first_at, bar.open = at, first
        if at >= bar.last_at:
            bar.last_at, bar.close = at, last
        bar.high, bar.low = max(bar.high, high), min(bar.low, low)
        bar.volume += size
        return True

    def close(self, until: datetime, *, now: datetime) -> list[Bar]:
        """Finish every bar that ends at or before `until`. A time without trades gives no bar."""
        self._closed_until = max(until, self._closed_until or until)
        done = sorted(start for start, bar in self._open.items() if bar.end <= until)
        return [self._finish(start, self._open.pop(start), now) for start in done]

    def _finish(self, start: datetime, bar: _Open, now: datetime) -> Bar:
        prices = (bar.open, bar.high, bar.low, bar.close)
        return Bar(self._instrument_id, start, bar.end, max(now, bar.end), *prices, bar.volume)


class InstrumentFeed:
    """All bars of one instrument. The larger ones are built from the minutes.

    Each connection gets a new feed. After a break, the finished minutes wait behind the gap.
    So bars always come out in order,
    and no larger bar is built from half of its minutes.
    """

    def __init__(self, instrument_id: UUID, calendar: TradingCalendar) -> None:
        self._calendar = calendar
        self._minutes = BarBuilder(instrument_id, Timeframe.M1, calendar)
        self._larger = {t: BarBuilder(instrument_id, t, calendar) for t in LIVE_TIMEFRAMES[1:]}
        self._waiting: list[Bar] = []
        self.gap: tuple[datetime, datetime] | None = None
        self.complete_until: datetime | None = None
        """Nothing before this moment is missing, except the gap."""

    def remember(self, bars: Iterable[Bar]) -> None:
        """Start again after a restart, with the minutes that were already saved."""
        for bar in bars:
            for builder in self._larger.values():
                builder.add_bar(bar)
                builder.close(bar.end, now=bar.end)
            self.complete_until = bar.end

    def trade(self, trade: Trade) -> bool:
        if self.gap is not None and trade.traded_at < self.gap[1]:
            return False
        return self._minutes.add_trade(trade)

    def close(self, until: datetime, *, now: datetime) -> list[tuple[Timeframe, Bar]]:
        self.complete_until = max(until, self.complete_until or until)
        done = self._minutes.close(until, now=now)
        if self.gap is not None:
            self._waiting += done
            return []
        return self._release(done, now)

    def open_gap(self, since: datetime | None, *, now: datetime) -> None:
        """The connection starts now, and nothing after `since` is certain.

        The gap ends with the minute that is running, because its first trades were missed.
        """
        session = self._calendar.session(now.date())
        if session is None or now < session.opens:
            return
        start = max(since or session.opens, session.opens)
        if minute := session.bar_at(start, Timeframe.M1):
            start = minute[0]
        running = session.bar_at(now, Timeframe.M1)
        end = running[1] if running else session.closes
        if start < end:
            self.gap = (start, end)

    def fill(self, bars: Sequence[Bar], *, now: datetime) -> list[tuple[Timeframe, Bar]]:
        """Close the gap with bars from history. They were not known before now, and say so."""
        if self.gap is None:
            return []
        start, end = self.gap
        found = sorted((bar for bar in bars if start <= bar.start < end), key=lambda bar: bar.start)
        waiting, self._waiting, self.gap = self._waiting, [], None
        return self._release([replace(bar, available_at=now) for bar in (*found, *waiting)], now)

    def _release(self, minutes: Iterable[Bar], now: datetime) -> list[tuple[Timeframe, Bar]]:
        out: list[tuple[Timeframe, Bar]] = []
        for bar in minutes:
            out.append((Timeframe.M1, bar))
            for builder in self._larger.values():
                builder.add_bar(bar)
            out += self._close_larger(bar.end, now)
        if self.complete_until is not None:
            out += self._close_larger(self.complete_until, now)
        return out

    def _close_larger(self, until: datetime, now: datetime) -> list[tuple[Timeframe, Bar]]:
        larger = self._larger.items()
        return [(timeframe, bar) for timeframe, b in larger for bar in b.close(until, now=now)]
