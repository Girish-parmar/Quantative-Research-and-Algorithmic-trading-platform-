"""What a broker tells us, in our own words."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantdesk.core.domain import Fill, Leg, Mode, OrderState, Side

ENDED = frozenset(
    {
        OrderState.FILLED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)
"""Nothing more can happen to an order in one of these states."""


class BrokerName(StrEnum):
    SIMULATED = "simulated"
    ALPACA = "alpaca"
    IBKR = "ibkr"


@dataclass(frozen=True, slots=True)
class BrokerOrder:
    client_order_id: str
    broker_order_id: str
    legs: tuple[Leg, ...]
    limit_price: Decimal | None
    state: OrderState
    filled: tuple[Decimal, ...]
    """For each leg, in the same order."""
    updated_at: datetime
    reason: str = ""

    @property
    def is_open(self) -> bool:
        return self.state not in ENDED


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    instrument_id: UUID | None
    """None if the broker holds something that we do not know."""
    symbol: str
    quantity: Decimal
    average_price: Decimal | None = None
    price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class BrokerAccount:
    account_id: UUID
    equity: Decimal
    cash: Decimal
    currency: str
    trading_blocked: bool
    as_of: datetime
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Submission:
    """The broker has the order. Whether it was accepted or filled comes with the updates."""

    client_order_id: str
    broker_order_id: str
    state: OrderState


@dataclass(frozen=True, slots=True)
class BrokerUpdate:
    """One message. The same one may arrive twice, late, or in the wrong order."""

    event_id: str
    order: BrokerOrder
    fill: Fill | None = None


@dataclass(frozen=True, slots=True)
class Connection:
    """Which broker an account of ours uses."""

    account_id: UUID
    broker: BrokerName
    mode: Mode
    connected_by: UUID
    connected_at: datetime
    capabilities: Mapping[str, object]
    """As the broker reported them when it was connected."""
    locked: bool = False
    """After a lockout. A person has to connect it again."""


@dataclass(frozen=True, slots=True)
class Status:
    """What the broker says right now. `problem` is filled in if it does not answer."""

    connection: Connection
    account: BrokerAccount | None
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]
    problem: str = ""


def signed(side: Side, quantity: Decimal) -> Decimal:
    return quantity if side is Side.BUY else -quantity
