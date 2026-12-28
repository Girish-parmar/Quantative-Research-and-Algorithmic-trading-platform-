"""Live prices, as they arrive and as they are kept."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from quantdesk.core.domain import Quote
from quantdesk.core.events import Event


@dataclass(frozen=True, slots=True)
class Trade:
    """One trade of anybody in the market."""

    instrument_id: UUID
    price: Decimal
    size: Decimal
    traded_at: datetime
    received_at: datetime


@dataclass(frozen=True, slots=True)
class Beat:
    """Nothing new, but the connection works."""


type PriceEvent = Trade | Quote | Beat


@dataclass(frozen=True, slots=True)
class LivePrice:
    """The newest known values. A missing side is None, never zero."""

    instrument_id: UUID
    bid: Decimal | None
    ask: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None
    last: Decimal | None
    priced_at: datetime
    """When the bid and ask were made at the exchange. A newer trade does not change it."""
    received_at: datetime
    gap_since: datetime | None
    """Trades after this moment are missing, so the newest bars are not complete."""


class PriceStatus(StrEnum):
    FRESH = "fresh"
    """The only one that a new entry may use."""
    STALE = "stale"
    GAP = "gap"
    BAD = "bad"
    CLOSED = "closed"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class WatchedPrice:
    instrument_id: UUID
    price: LivePrice | None
    status: PriceStatus


class BarClosed(Event):
    """A finished bar. It is saved in the same transaction and never changes."""

    name: ClassVar[str] = "livedata.bar_closed"
    instrument_id: UUID
    timeframe: str
    start: datetime
    end: datetime
    available_at: datetime
