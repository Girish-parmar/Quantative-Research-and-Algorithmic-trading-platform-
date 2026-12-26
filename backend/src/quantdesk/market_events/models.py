"""Events and restrictions. Each one is visible only from the moment it was announced."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from quantdesk.market_events.errors import EventError


class EventKind(StrEnum):
    EARNINGS = "earnings"
    EX_DIVIDEND = "ex_dividend"
    SPLIT = "split"
    EXPIRY = "expiry"
    CENTRAL_BANK = "central_bank"
    INFLATION = "inflation"
    JOBS = "jobs"
    HALT = "halt"
    SHORT_SALE = "short_sale"
    BROKER = "broker"


RESTRICTIONS = frozenset({EventKind.HALT, EventKind.SHORT_SALE, EventKind.BROKER})
_NEED_INSTRUMENT = frozenset(
    {EventKind.EARNINGS, EventKind.EX_DIVIDEND, EventKind.SPLIT, EventKind.SHORT_SALE, EventKind.BROKER}
)


@dataclass(frozen=True, slots=True)
class NewEvent:
    kind: EventKind
    instrument_id: UUID | None
    """None means the whole market."""
    starts_at: datetime
    ends_at: datetime | None
    """A restriction without an end is still active."""
    available_at: datetime
    """When the public could first know it."""
    source: str
    title: str

    def __post_init__(self) -> None:
        times = [self.starts_at, self.available_at, *([self.ends_at] if self.ends_at else [])]
        if any(moment.utcoffset() is None for moment in times):
            raise EventError("Every time of an event needs a time zone.")
        if self.ends_at is not None and self.ends_at < self.starts_at:
            raise EventError("An event cannot end before it starts.")
        if not self.source.strip() or not self.title.strip():
            raise EventError("An event needs a title and a source.")
        if self.instrument_id is None and self.kind in _NEED_INSTRUMENT:
            raise EventError("This kind of event belongs to one instrument.")


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketEvent(NewEvent):
    """One version. A change adds a version, so the past keeps what was known then."""

    key: UUID
    version: int
    cancelled: bool
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class EarningsDate:
    status: Literal["known", "unknown", "none"]
    """"none" is only for instruments that never report, such as funds."""
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class HaltNotice:
    symbol: str
    reason: str
    halted_at: datetime
    resumes_at: datetime | None
