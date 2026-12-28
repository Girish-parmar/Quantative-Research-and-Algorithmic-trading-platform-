"""An order as we saved it, and what a comparison with the broker found."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from uuid import UUID

from quantdesk.brokers.models import BrokerOrder
from quantdesk.core.domain import Fill, Leg, OrderIntent, OrderState
from quantdesk.core.ids import client_order_id
from quantdesk.orders.lifecycle import FINAL
from quantdesk.risk.models import units_of


@dataclass(frozen=True, slots=True)
class Seen:
    """The market when the order was made. Its real price is compared with it later."""

    bid: Decimal
    ask: Decimal
    daily_volume: Decimal | None = None
    daily_volatility: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Part:
    """This order is one part of a larger entry."""

    of: UUID
    """The step of the strategy."""
    number: int
    units: int
    """Of the whole entry. All parts together never trade more."""
    limit: Decimal
    """No part has a worse price."""
    began_at: datetime
    ends_at: datetime
    """No part begins later, and what is left then is cancelled."""
    lives: int
    """After so many seconds this part is cancelled."""


@dataclass(frozen=True, slots=True)
class SavedOrder:
    intent: OrderIntent
    """With the approved quantities, as soon as risk has decided."""
    state: OrderState
    created_at: datetime
    updated_at: datetime
    version: int = 1
    """Goes up with every change, so two processes cannot overwrite each other."""
    filled: tuple[Decimal, ...] = ()
    """For each leg. Empty means nothing."""
    entry_id: UUID | None = None
    """The step that opened the position to which this order belongs."""
    planned_loss: Decimal | None = None
    broker_order_id: str = ""
    reason: str = ""
    sent_at: datetime | None = None
    missing_since: datetime | None = None
    """When the broker first said that it does not have this order."""
    cancel_asked: bool = False
    cancel_told_at: datetime | None = None
    approved_by: UUID | None = None
    """The person who agreed, if one had to."""
    seen: Seen | None = None
    """Only for an order with one leg."""
    part: Part | None = None

    @property
    def id(self) -> str:
        return client_order_id(self.intent.intent_id)

    @property
    def is_open(self) -> bool:
        return self.state not in FINAL

    @property
    def done(self) -> tuple[Decimal, ...]:
        return self.filled or (Decimal(0),) * len(self.intent.legs)

    @property
    def units_done(self) -> int:
        """Of several legs the one that is furthest counts, so it is never too little."""
        units = units_of(self.intent.legs)
        parts = zip(self.done, self.intent.legs, strict=True)
        return int(max(done * units / leg.quantity for done, leg in parts).to_integral_value(ROUND_CEILING))

    @property
    def left(self) -> tuple[Leg, ...]:
        """What may still be filled."""
        parts = zip(self.intent.legs, self.done, strict=True)
        return tuple(
            Leg(leg.instrument_id, leg.side, leg.quantity - done, leg.opens_position)
            for leg, done in parts
            if leg.quantity > done
        )


@dataclass(frozen=True, slots=True)
class Message:
    """One message from the broker about an order of ours."""

    event_id: str
    received_at: datetime
    order: BrokerOrder
    fill: Fill | None = None


@dataclass(frozen=True, slots=True)
class OrderEvent:
    """One line of the story of an order: a change of ours, or a message from the broker."""

    event_id: str
    at: datetime
    state: OrderState
    from_broker: bool
    text: str


class Problem(StrEnum):
    NOT_COMPARED = "not_compared"
    UNKNOWN_ORDER = "unknown_order"
    ENDED_ORDER = "ended_order"
    UNCLEAR_ORDER = "unclear_order"
    TRADE = "trade"
    POSITION = "position"
    CASH = "cash"


@dataclass(frozen=True, slots=True)
class Finding:
    problem: Problem
    text: str
    subject: str = ""
    """An order ID, a symbol or a currency."""
    ours: Decimal | None = None
    theirs: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Check:
    """One comparison with the broker."""

    account_id: UUID
    at: datetime
    findings: tuple[Finding, ...] = ()

    @property
    def is_clean(self) -> bool:
        return not self.findings
