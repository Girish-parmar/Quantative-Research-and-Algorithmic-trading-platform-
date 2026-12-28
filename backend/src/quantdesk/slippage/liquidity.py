"""Refuses contracts that trade too little. The limits come from the owner's file."""

from dataclasses import dataclass
from decimal import Decimal

from quantdesk.core.domain import Side
from quantdesk.instruments.models import Kind
from quantdesk.slippage.errors import IlliquidError
from quantdesk.slippage.models import Market


@dataclass(frozen=True, slots=True)
class Limits:
    max_share_of_volume: Decimal
    max_option_spread: Decimal


def _price_problem(side: Side, market: Market, *, closing: bool) -> str | None:
    if not market.ask:
        return "There is no ask, so nobody sells it now."
    if market.bid is not None and market.bid > market.ask:
        return "The quote is crossed: the bid is above the ask."
    buying_back = closing and side is Side.BUY
    if not market.bid and not buying_back:
        return "There is no bid, so nobody buys it now."
    return None


def _size_problem(kind: Kind, quantity: Decimal, market: Market, limits: Limits) -> str | None:
    if market.daily_volatility is None:
        return "The volatility is not known."
    if not market.daily_volume:
        return "The daily volume is zero or not known."
    if quantity / market.daily_volume > limits.max_share_of_volume:
        return f"The order is more than {limits.max_share_of_volume:%} of the daily volume."
    if kind is Kind.OPTION and 2 * market.half_spread > limits.max_option_spread:
        return f"The spread is more than {limits.max_option_spread:%} of the price."
    return None


def check_liquidity(
    kind: Kind, side: Side, quantity: Decimal, market: Market, limits: Limits, *, closing: bool = False
) -> None:
    """Raise IlliquidError if the order must not be made. The size limits do not stop a way out."""
    problem = _price_problem(side, market, closing=closing)
    if problem is None and not closing:
        problem = _size_problem(kind, quantity, market, limits)
    if problem:
        raise IlliquidError(problem, action="Choose a smaller order or a contract that trades more.")


def liquidity_score(kind: Kind, quantity: Decimal, market: Market, limits: Limits) -> Decimal:
    """From 0 to 1: how much room is left before the nearest limit. 0 means refused or just at it."""
    try:
        check_liquidity(kind, Side.BUY, quantity, market, limits)
    except IlliquidError:
        return Decimal(0)
    used = quantity / (market.daily_volume or quantity) / limits.max_share_of_volume
    if kind is Kind.OPTION:
        used = max(used, 2 * market.half_spread / limits.max_option_spread)
    return 1 - used
