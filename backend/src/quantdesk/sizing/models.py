"""Sizing methods, and what must be known to use them."""

from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal

from quantdesk.core.money import InvalidAmountError, to_decimal
from quantdesk.sizing.errors import SizingError

FEWEST_TRADES = 30


@dataclass(frozen=True, slots=True)
class PastTrades:
    """Closed trades of the same strategy, known at the time of the signal."""

    count: int
    win_rate: Decimal
    payoff: Decimal
    """The average win divided by the average loss."""


@dataclass(frozen=True, slots=True)
class SizingSnapshot:
    """What is known when the size is chosen. What is not known is None, and then the size is zero."""

    as_of: datetime
    equity: Decimal | None
    cash: Decimal | None
    """Free cash. Money for working orders is already taken off."""
    price: Decimal | None
    """The worst price this order may get, so the ask or the limit."""
    multiplier: Decimal | None
    cost_per_unit: Decimal | None
    daily_volume: Decimal | None
    held_value: Decimal | None
    """What is already held or being bought of this instrument, as a value above zero."""
    max_order_value: Decimal | None
    """Shares of equity: 0.05 is 5%."""
    max_position: Decimal | None
    max_share_of_volume: Decimal | None
    volatility: Decimal | None = None
    """For one year: 0.20 is 20%."""
    stop_distance: Decimal | None = None
    """The loss for one unit of price movement to the stop, before the multiplier."""
    past_trades: PastTrades | None = None


@dataclass(frozen=True, slots=True)
class Sized:
    quantity: Decimal
    wanted: Decimal
    """What the method asked for, before the limits."""
    reason: str
    """What made it smaller. Empty if nothing did."""


def _check(item: object, highest: dict[str, str]) -> None:
    """Every number is exact, above zero and not above its highest value."""
    for field in fields(item):  # type: ignore[arg-type]
        name = field.name
        try:
            value = to_decimal(getattr(item, name))
        except InvalidAmountError as error:
            raise SizingError(f"{name}: {error.message}") from None
        limit = highest.get(name)
        if value <= 0 or (limit is not None and value > Decimal(limit)):
            raise SizingError(f"{name} must be above zero{f' and at most {limit}' if limit else ''}.")
        object.__setattr__(item, name, value)


@dataclass(frozen=True, slots=True)
class FixedQuantity:
    quantity: Decimal

    def __post_init__(self) -> None:
        _check(self, {})
        if self.quantity != self.quantity.to_integral_value():
            raise SizingError("quantity must be a whole number.")


@dataclass(frozen=True, slots=True)
class FixedAmount:
    amount: Decimal

    def __post_init__(self) -> None:
        _check(self, {})


@dataclass(frozen=True, slots=True)
class ShareOfEquity:
    share: Decimal

    def __post_init__(self) -> None:
        _check(self, {"share": "1"})


@dataclass(frozen=True, slots=True)
class VolatilityTarget:
    """The position moves about as much in a year as `target` says: 0.10 is 10% of the equity."""

    target: Decimal

    def __post_init__(self) -> None:
        _check(self, {"target": "0.5"})


@dataclass(frozen=True, slots=True)
class RiskPerTrade:
    """The share of equity that is lost if the stop is reached at its price."""

    risk: Decimal

    def __post_init__(self) -> None:
        _check(self, {"risk": "0.05"})


@dataclass(frozen=True, slots=True)
class CappedKelly:
    """A part of the Kelly size, because the full one is far too large when the edge is only estimated."""

    fraction: Decimal
    cap: Decimal
    """The largest share of equity, whatever the past trades say."""

    def __post_init__(self) -> None:
        _check(self, {"fraction": "0.5", "cap": "0.5"})


type Method = FixedQuantity | FixedAmount | ShareOfEquity | VolatilityTarget | RiskPerTrade | CappedKelly
