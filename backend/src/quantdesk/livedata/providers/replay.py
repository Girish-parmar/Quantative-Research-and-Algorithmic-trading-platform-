"""Plays minutes as trades: saved ones with a clock of their own, or made-up ones in real time."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import UUID

from quantdesk.core.clock import Clock, SimulatedClock
from quantdesk.core.domain import Bar, Quote
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.ports import MinuteHistory

_NONE = Decimal(0)
_MINUTE = timedelta(minutes=1)


def _trades(bar: Bar) -> list[Trade]:
    """Four trades that give exactly this bar. Their order inside the minute is a guess."""
    last = bar.end - timedelta(seconds=1)
    step = (last - bar.start) / 3
    prices = (bar.open, bar.low, bar.high, bar.close)
    times = (bar.start, bar.start + step, bar.start + 2 * step, last)
    sizes = (bar.volume, _NONE, _NONE, _NONE)
    return [
        Trade(bar.instrument_id, price, size, at, at)
        for at, price, size in zip(times, prices, sizes, strict=True)
    ]


class Replay:
    """It moves its own clock, so a whole day takes seconds."""

    name = "replay"

    def __init__(self, history: MinuteHistory, clock: SimulatedClock, start: datetime, end: datetime) -> None:
        self._history = history
        self._clock = clock
        self._start = start
        self._end = end

    async def stream(
        self, instrument_ids: Sequence[UUID], since: datetime | None = None
    ) -> AsyncGenerator[PriceEvent]:
        yield Beat()
        by_moment: dict[datetime, list[Trade]] = {self._end: []}
        for instrument_id in instrument_ids:
            for bar in await self._history.minutes(instrument_id, self._start, self._end) or ():
                by_moment.setdefault(bar.end, [])
                for trade in _trades(bar):
                    by_moment.setdefault(trade.traded_at, []).append(trade)
        first = since or self._clock.now()
        for at in sorted(moment for moment in by_moment if moment >= first):
            self._clock.move_to(at)
            yield Beat()
            for trade in by_moment[at]:
                yield trade


class SamplePrices:
    """Shows made-up minutes at the moment when they would happen, with a bid and an ask."""

    name = "sample"
    _SPREAD = Decimal("0.0002")
    _CENT = Decimal("0.01")
    _SIZE = Decimal(1000)

    def __init__(
        self,
        minutes: MinuteHistory,
        clock: Clock,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._minutes = minutes
        """It knows the minute that is still running, so nothing else may ask it."""
        self._clock = clock
        self._sleep = sleep

    async def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        seen = self._clock.now()
        while True:
            yield Beat()
            now = self._clock.now()
            for instrument_id in instrument_ids:
                known = [
                    trade for trade in await self._since(instrument_id, seen, now) if trade.traded_at <= now
                ]
                for trade in known:
                    if trade.traded_at > seen:
                        yield replace(trade, received_at=now)
                if known and known[-1].traded_at >= _minute(now):
                    yield self._quote(known[-1], now)
            seen = now
            await self._sleep(1)

    async def _since(self, instrument_id: UUID, seen: datetime, now: datetime) -> list[Trade]:
        bars = await self._minutes.minutes(instrument_id, _minute(seen), _minute(now) + _MINUTE)
        return [trade for bar in bars or () for trade in _trades(bar)]

    def _quote(self, trade: Trade, now: datetime) -> Quote:
        half = max(self._CENT, (trade.price * self._SPREAD).quantize(self._CENT)) / 2
        bid = (trade.price - half).quantize(self._CENT, ROUND_FLOOR)
        ask = (trade.price + half).quantize(self._CENT, ROUND_CEILING)
        return Quote(trade.instrument_id, bid, ask, self._SIZE, self._SIZE, now, now)


def _minute(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)
