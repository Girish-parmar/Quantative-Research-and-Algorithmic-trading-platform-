"""Fits the size effect to real fills."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from quantdesk.core.domain import Side
from quantdesk.slippage.models import Market, SquareRootImpact

MIN_FILLS = 100


@dataclass(frozen=True, slots=True)
class Observation:
    """One fill, with the market that was seen when the order was made."""

    side: Side
    quantity: Decimal
    price: Decimal
    market: Market

    @property
    def real_share(self) -> Decimal:
        """The distance from the middle price, as a share of it. Below zero means a better price."""
        middle = self.market.middle
        worse = self.price - middle if self.side is Side.BUY else middle - self.price
        return worse / middle


@dataclass(frozen=True, slots=True)
class Fit:
    k: Decimal
    fills: int
    real_against_expected: Decimal
    """Real slippage divided by the slippage expected with the starting strength. 1 is as expected."""


def fit(seen: Sequence[Observation]) -> Fit | None:
    """Least squares through zero, on what is left after half the spread. None with too few fills."""
    if len(seen) < MIN_FILLS:
        return None
    effects = [item.market.size_effect(item.quantity) for item in seen]
    left = [item.real_share - item.market.half_spread for item in seen]
    square = sum((x * x for x in effects), Decimal(0))
    expected = sum((SquareRootImpact().share(item.quantity, item.market) for item in seen), Decimal(0))
    if not square or not expected:
        return None
    k = sum((x * y for x, y in zip(effects, left, strict=True)), Decimal(0)) / square
    real = sum((item.real_share for item in seen), Decimal(0))
    return Fit(max(k, Decimal(0)), len(seen), real / expected)
