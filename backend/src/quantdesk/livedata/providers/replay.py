"""Plays saved minutes again as trades. It moves its own clock, so a whole day takes seconds."""

from collections.abc import AsyncGenerator, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.ports import MinuteHistory

_NONE = Decimal(0)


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
