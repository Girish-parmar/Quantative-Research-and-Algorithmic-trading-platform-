"""What the engine knows of the trades of one strategy, and what one turn did."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple
from uuid import UUID

from quantdesk.core.domain import Leg
from quantdesk.orders.models import SavedOrder

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Held:
    """One open trade: everything that began with the same entry."""

    entry_id: UUID
    opened_at: datetime
    quantities: Mapping[UUID, Decimal]
    """Below zero is sold short."""
    money: Decimal
    """Everything it brought minus everything it took, after fees. The full value counts for a future too."""
    paid: Decimal
    """The most that was in it, without a sign. Its result is measured against this."""


@dataclass(frozen=True, slots=True)
class Trades:
    """Of one strategy on one account."""

    held: tuple[Held, ...] = ()
    results: tuple[Decimal, ...] = ()
    """Of the closed trades, after fees."""


@dataclass(frozen=True, slots=True)
class Wanted:
    """An order before it has an ID: what to trade, and at which price."""

    legs: tuple[Leg, ...]
    limit_price: Decimal
    planned_loss: Decimal | None = None
    """For one unit, if there is a stop."""


class Span(NamedTuple):
    """How much was traded in some minutes of a past day."""

    start: datetime
    end: datetime
    volume: Decimal


@dataclass(frozen=True, slots=True)
class Turn:
    """What one look at a strategy did."""

    orders: tuple[SavedOrder, ...] = ()
    notes: tuple[str, ...] = ()
