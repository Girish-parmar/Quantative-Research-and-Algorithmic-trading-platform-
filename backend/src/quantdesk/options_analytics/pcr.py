"""Put-call ratios (section 3). A high ratio can mean fear or hedging, so no direction is assumed."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from math import sqrt

from quantdesk.instruments.models import Right
from quantdesk.options_analytics.models import Choices, Holding


@dataclass(frozen=True, slots=True)
class Ratio:
    value: float | None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Ratios:
    interest: Ratio
    volume: Ratio
    modified: Ratio


def expected_move(price: float, volatility: float, days: float) -> float:
    """How far the price normally moves in this many calendar days."""
    return price * volatility * sqrt(days / 365)


def put_call_ratios(
    holdings: Sequence[Holding], today: date, price: float | None, volatility: float | None, choices: Choices
) -> Ratios:
    calls = _total(holdings, Right.CALL, lambda h: h.open_interest)
    if calls is None or calls < choices.fewest_calls:
        few = Ratio(None, f"the open interest of calls is missing or below {choices.fewest_calls}")
        return Ratios(few, few, few)
    return Ratios(
        _ratio(holdings, lambda h: h.open_interest, "open interest"),
        _ratio(holdings, lambda h: h.volume, "volume"),
        _modified(holdings, today, price, volatility, choices),
    )


def _total(
    holdings: Sequence[Holding], right: Right, number: Callable[[Holding], float | None]
) -> float | None:
    """None if any part is missing."""
    found = [number(h) for h in holdings if h.right is right]
    if not found or any(value is None for value in found):
        return None
    return sum(value or 0 for value in found)


def _ratio(holdings: Sequence[Holding], number: Callable[[Holding], float | None], name: str) -> Ratio:
    puts, calls = (_total(holdings, right, number) for right in (Right.PUT, Right.CALL))
    if puts is None or not calls:
        return Ratio(None, f"the {name} is missing for some contracts, or there is none for calls")
    return Ratio(puts / calls)


def _modified(
    holdings: Sequence[Holding], today: date, price: float | None, volatility: float | None, choices: Choices
) -> Ratio:
    """Weighted by delta, and only for strikes that the price can normally reach."""
    if price is None or volatility is None:
        return Ratio(None, "the price or the implied volatility of the day is missing")

    def counts(holding: Holding) -> bool:
        days = (holding.expiry - today).days
        if not choices.min_days <= days <= choices.max_days:
            return False
        return abs(float(holding.strike) - price) <= expected_move(price, volatility, days)

    def risk(holding: Holding) -> float | None:
        if holding.delta is None or holding.open_interest is None:
            return None
        return abs(holding.delta) * holding.open_interest * float(holding.multiplier)

    return _ratio([holding for holding in holdings if counts(holding)], risk, "delta or open interest")
