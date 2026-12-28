"""One made-up trading morning, seen as trades. It has known bars."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

from quantdesk.core.domain import Bar, Session, Timeframe
from quantdesk.history.providers.synthetic import synthetic_bars
from quantdesk.market_events.providers.us import UsCalendar

SPY, QQQ = UUID(int=1), UUID(int=2)
CALENDAR = UsCalendar()


def _session() -> Session:
    found = CALENDAR.session(date(2024, 11, 29))  # a half day: 210 minutes
    assert found is not None
    return found


SESSION = _session()
OPEN = SESSION.opens
MINUTE, SECOND = timedelta(minutes=1), timedelta(seconds=1)


def minutes(instrument_id: UUID = SPY, seed: int = 1) -> list[Bar]:
    raw = synthetic_bars([SESSION], Timeframe.M1, seed=seed, first_price=D("600.10"))
    return [bar.checked(instrument_id) for bar in raw]


def combined(bars: Sequence[Bar], timeframe: Timeframe) -> list[Bar]:
    """Larger bars, calculated in the plainest way."""
    result = []
    for start, end in SESSION.bar_times(timeframe):
        part = [bar for bar in bars if start <= bar.start < end]
        if part:
            prices = part[0].open, max(b.high for b in part), min(b.low for b in part), part[-1].close
            volume = sum((b.volume for b in part), D(0))
            result.append(Bar(part[0].instrument_id, start, end, end, *prices, volume))
    return result


class SavedMinutes:
    """Minute bars from a source of past prices. It can be late, as the free plan is."""

    def __init__(self, *bars: Bar) -> None:
        self.bars = list(bars)
        self.ready = True
        self.asked: list[tuple[datetime, datetime]] = []

    async def minutes(self, instrument_id: UUID, start: datetime, end: datetime) -> list[Bar] | None:
        self.asked.append((start, end))
        if not self.ready:
            return None
        return [b for b in self.bars if b.instrument_id == instrument_id and start <= b.start < end]


NOT_STARTED = datetime(2024, 11, 29, 14, 0, tzinfo=UTC)
