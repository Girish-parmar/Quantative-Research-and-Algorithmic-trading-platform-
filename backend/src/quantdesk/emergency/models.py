"""Levels, and what the watchdog remembers on its own disk."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import IntEnum
from uuid import UUID

from quantdesk.brokers.ports import InstrumentBook


class Level(IntEnum):
    NORMAL = 0
    PAUSE = 1
    """No new entries. Exits go on."""
    CANCEL = 2
    """Also cancel working entry orders. Orders that only protect stay."""
    FLATTEN = 3
    """Also close every position, with controlled limit orders."""
    LOCKOUT = 4
    """Disconnect the broker. A new login is needed."""


@dataclass(frozen=True, slots=True)
class Event:
    """One line of the history. With a level it is a change, without one it says what was done."""

    id: UUID
    account_id: UUID
    at: datetime
    source: str
    """Who did it: "app", "watchdog" or "command line"."""
    text: str
    level: Level | None = None
    person: UUID | None = None


@dataclass(frozen=True, slots=True)
class Contact:
    """How to reach the broker without software. The owner fills it in."""

    phone: str = ""
    website: str = ""


@dataclass(frozen=True, slots=True)
class Standing:
    """The level of one account."""

    account_id: UUID
    level: Level
    reason: str = ""
    source: str = ""
    at: datetime | None = None
    event_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Try:
    """One attempt to close a position."""

    number: int
    order_id: str
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class Local:
    """What the disk of the watchdog knows about one account. It needs no database."""

    standing: Standing
    waiting: tuple[Event, ...] = ()
    """Not in the database yet."""
    began_at: datetime | None = None
    """When the watchdog began to act on this level."""
    done: bool = False
    told_at: datetime | None = None
    tries: Mapping[UUID, Try] = field(default_factory=dict)
    said: tuple[str, ...] = ()
    """What was written in the history for this level, so that it is not repeated."""


@dataclass(frozen=True, slots=True)
class Known:
    """What the watchdog needs to act without the database."""

    account_id: UUID
    broker: str
    login: Mapping[str, str]
    book: InstrumentBook
    connected_at: datetime | None = None
    contact: Contact = Contact()


@dataclass(frozen=True, slots=True)
class Pace:
    """How a position is closed. Each try accepts a price that is a bit worse, up to the owner's limit."""

    most_distance: Decimal
    most_option_distance: Decimal
