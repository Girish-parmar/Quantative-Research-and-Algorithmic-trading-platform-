"""Models of the price an order really gets. Each returns a share of the middle price.

A larger order never gets a better price: every model grows with the size or ignores it.
"""

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Protocol

from quantdesk.core.domain import Side
from quantdesk.core.money import to_decimal
from quantdesk.slippage.errors import SlippageError

START_K = Decimal(1)
"""The strength of the size effect until there are enough fills (my choice)."""

_MOST_ROOM = Decimal("0.01")
"""Risk refuses a limit that is 2% away from the middle price (my choice)."""


@dataclass(frozen=True, slots=True)
class Market:
    """What was known when the order was made. A missing value is None, never zero."""

    bid: Decimal | None
    ask: Decimal | None
    daily_volume: Decimal | None
    """The average of the past days, in shares or contracts of this instrument."""
    daily_volatility: Decimal | None
    """A normal day's move as a share of the price: 0.02 is 2%."""

    def __post_init__(self) -> None:
        for value in (self.bid, self.ask, self.daily_volume, self.daily_volatility):
            if value is not None and to_decimal(value) < 0:
                raise SlippageError("A price, volume or volatility is below zero.")

    @property
    def middle(self) -> Decimal:
        """Without a bid, nobody pays anything, so it counts from zero. Only a way out may use that."""
        bid = self.bid or Decimal(0)
        if not self.ask or bid > self.ask:
            raise SlippageError("There is no usable bid and ask.")
        return (bid + self.ask) / 2

    @property
    def half_spread(self) -> Decimal:
        """As a share of the middle price."""
        return (self.middle - (self.bid or Decimal(0))) / self.middle

    def size_effect(self, quantity: Decimal) -> Decimal:
        """How much this size moves the price, before the strength `k` is applied."""
        if not self.daily_volume or self.daily_volatility is None:
            raise SlippageError("The daily volume or volatility is not known.")
        return self.daily_volatility * (quantity / self.daily_volume).sqrt()


class SlippageModel(Protocol):
    def share(self, quantity: Decimal, market: Market) -> Decimal:
        """The expected distance from the middle price, as a share of it."""


def _not_below_zero(value: Decimal) -> None:
    if to_decimal(value) < 0:
        raise SlippageError("A slippage model below zero would reward larger orders.")


@dataclass(frozen=True, slots=True)
class FixedSlippage:
    """Always the same share, but never less than half the spread."""

    value: Decimal

    def __post_init__(self) -> None:
        _not_below_zero(self.value)

    def share(self, quantity: Decimal, market: Market) -> Decimal:
        return max(self.value, market.half_spread)


@dataclass(frozen=True, slots=True)
class SpreadSlippage:
    """Half the spread. Only for orders that are small beside the volume."""

    def share(self, quantity: Decimal, market: Market) -> Decimal:
        return market.half_spread


@dataclass(frozen=True, slots=True)
class SquareRootImpact:
    """Half the spread + k x daily volatility x the root of the size share."""

    k: Decimal = START_K

    def __post_init__(self) -> None:
        _not_below_zero(self.k)

    def share(self, quantity: Decimal, market: Market) -> Decimal:
        return market.half_spread + self.k * market.size_effect(quantity)


def expected_price(
    model: SlippageModel, side: Side, quantity: Decimal, market: Market, tick: Decimal
) -> Decimal:
    """Rounded to a tick in the bad direction. A sale never goes below zero."""
    if quantity <= 0:
        raise SlippageError("The quantity must be above zero.")
    distance = market.middle * model.share(quantity, market)
    if side is Side.BUY:
        return ((market.middle + distance) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    price = ((market.middle - distance) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    return max(price, Decimal(0))


def room_for(volatility: Decimal | None, most: Decimal, k: Decimal = START_K) -> Decimal:
    """How far the largest allowed order moves the price. `most` is its share of the daily volume."""
    return Decimal(0) if volatility is None else min(k * volatility * most.sqrt(), _MOST_ROOM)


@dataclass(frozen=True, slots=True)
class Expected:
    price: Decimal
    share: Decimal
    """The distance from the middle price, as a share of it."""
    k: Decimal
    fitted_on: int
    """The number of fills behind `k`. 0 means that it is the starting guess."""
    size_counted: bool
    """False if the volume or volatility is not known, so only half the spread is counted."""
