"""Option prices, Greeks and implied volatility, for many contracts at once.

European options use Black-Scholes with a steady dividend yield. American options use a
Leisen-Reimer tree. Research numbers: never used as the price of an order.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from math import erf, inf, isfinite, sqrt
from typing import Any, ClassVar

import numpy as np

from quantdesk.indicators.models import Array

type Flags = np.ndarray[Any, np.dtype[np.bool_]]

_STEPS = 101
_LOWEST, _HIGHEST = 0.01, 5.0
_HALVINGS = 26
_MAX_DOUBT = 0.05
"""Half the spread may move the volatility by at most 5 points."""
_MAX_SPREAD = 0.5
_FAR_STRIKE = 0.15
_SHORTEST_DAYS, _LONGEST_DAYS = 7, 90


@dataclass(frozen=True, slots=True, eq=False)
class Terms:
    """One place in each array for each contract. Rates are yearly and steady: 0.04 is 4%."""

    is_call: Flags
    spot: Array
    strike: Array
    years: Array
    rate: Array
    dividend_yield: Array

    numbers: ClassVar = ("spot", "strike", "years", "rate", "dividend_yield")

    @property
    def usable(self) -> Flags:
        finite = np.all([np.isfinite(getattr(self, name)) for name in self.numbers], axis=0)
        positive = (self.spot > 0) & (self.strike > 0) & (self.years > 0)
        return np.asarray(finite & positive, dtype=np.bool_)

    def pick(self, chosen: Any) -> "Terms":
        return Terms(self.is_call[chosen], *(getattr(self, name)[chosen] for name in self.numbers))

    @property
    def sign(self) -> Array:
        return np.where(self.is_call, 1.0, -1.0)

    @property
    def exercise_value(self) -> Array:
        return np.maximum(self.sign * (self.spot - self.strike), 0)


@dataclass(frozen=True, slots=True, eq=False)
class Greeks:
    """For one share. Vega and rho are for a change of 1.00, and theta is for one year."""

    delta: Array
    gamma: Array
    vega: Array
    theta: Array
    rho: Array


def _erf(x: Array) -> Array:
    return np.array([erf(value) for value in x.tolist()])


def _normal(x: Array) -> Array:
    return 0.5 * (1 + _erf(x / sqrt(2)))


def _d1_d2(terms: Terms, volatility: Array) -> tuple[Array, Array]:
    spread = volatility * np.sqrt(terms.years)
    drift = (terms.rate - terms.dividend_yield) * terms.years
    d1 = (np.log(terms.spot / terms.strike) + drift) / spread + spread / 2
    return d1, d1 - spread


def european_price(terms: Terms, volatility: Array) -> Array:
    d1, d2 = _d1_d2(terms, volatility)
    sign = terms.sign
    stock = terms.spot * np.exp(-terms.dividend_yield * terms.years) * _normal(sign * d1)
    cash = terms.strike * np.exp(-terms.rate * terms.years) * _normal(sign * d2)
    return np.asarray(sign * (stock - cash))


def european_greeks(terms: Terms, volatility: Array) -> Greeks:
    d1, d2 = _d1_d2(terms, volatility)
    sign, root = terms.sign, np.sqrt(terms.years)
    paid_out = np.exp(-terms.dividend_yield * terms.years)
    cash = terms.strike * np.exp(-terms.rate * terms.years)
    bell = np.exp(-d1 * d1 / 2) / sqrt(2 * np.pi)
    delta = sign * paid_out * _normal(sign * d1)
    held = sign * cash * _normal(sign * d2)
    vega = terms.spot * paid_out * bell * root
    return Greeks(
        delta=delta,
        gamma=paid_out * bell / (terms.spot * volatility * root),
        vega=vega,
        theta=-vega * volatility / (2 * terms.years)
        - terms.rate * held
        + terms.dividend_yield * terms.spot * delta,
        rho=held * terms.years,
    )


def _tree_chance(d: Array) -> Array:
    """The second method of Peizer and Pratt, as used by Leisen and Reimer."""
    part: Array = d / (_STEPS + 1 / 3 + 0.1 / (_STEPS + 1))
    chance: Array = 0.5 + np.sign(d) * np.sqrt(0.25 - 0.25 * np.exp(-part * part * (_STEPS + 1 / 6)))
    return chance


def american_price(terms: Terms, volatility: Array) -> Array:
    step = terms.years / _STEPS
    d1, d2 = _d1_d2(terms, volatility)
    up_chance, share_chance = _tree_chance(d2), _tree_chance(d1)
    sure = (up_chance < 1e-9) | (up_chance > 1 - 1e-9)  # so far from the strike that nothing can change
    up_chance = np.where(sure, 0.5, up_chance)
    growth = np.exp((terms.rate - terms.dividend_yield) * step)
    up = growth * np.where(sure, 1, share_chance / up_chance)
    down = (growth - up_chance * up) / (1 - up_chance)
    discount = np.exp(-terms.rate * step)
    sign, strike = terms.sign[:, None], terms.strike[:, None]
    ups = np.arange(_STEPS + 1)
    prices = terms.spot[:, None] * up[:, None] ** ups * down[:, None] ** (_STEPS - ups)
    values = np.maximum(sign * (prices - strike), 0)
    rise, fall = (discount * up_chance)[:, None], (discount * (1 - up_chance))[:, None]
    for _ in range(_STEPS):
        prices = prices[:, :-1] / down[:, None]
        values = np.maximum(rise * values[:, 1:] + fall * values[:, :-1], sign * (prices - strike))
    result: Array = np.where(sure, _without_doubt(terms), values[:, 0])
    return result


def _without_doubt(terms: Terms) -> Array:
    """Exercise now, or hold to the end when the result is certain."""
    later = terms.spot * np.exp(-terms.dividend_yield * terms.years) - terms.strike * np.exp(
        -terms.rate * terms.years
    )
    return np.maximum(terms.exercise_value, terms.sign * later)


def american_delta(terms: Terms, volatility: Array) -> Array:
    step = terms.spot * 0.005
    higher = american_price(replace(terms, spot=terms.spot + step), volatility)
    lower = american_price(replace(terms, spot=terms.spot - step), volatility)
    return (higher - lower) / (2 * step)


# ---- implied volatility ----


def quote_problem(bid: float, ask: float) -> str:
    """Empty for a quote that can be used."""
    if not (isfinite(bid) and isfinite(ask)):
        return "a price is missing"
    if bid > ask:
        return "the quote is crossed"
    if bid <= 0:
        return "the bid is zero"
    return "the spread is too wide" if ask - bid > _MAX_SPREAD * (ask + bid) / 2 else ""


@dataclass(frozen=True, slots=True, eq=False)
class Implied:
    """NaN and a reason where there is no reliable value."""

    values: Array
    problems: tuple[str, ...]


def implied_volatility(terms: Terms, bid: Array, ask: Array) -> Implied:
    """From the middle price, with American pricing. A doubtful quote gives no value."""
    problems = [quote_problem(b, a) for b, a in zip(bid.tolist(), ask.tolist(), strict=True)]
    for index in np.flatnonzero(~terms.usable).tolist():
        problems[index] = problems[index] or "the price, strike or time to expiry is not usable"
    values = np.full(len(problems), np.nan)
    good = np.array([index for index, problem in enumerate(problems) if not problem], dtype=np.intp)
    if len(good):
        found, notes = _solve(terms.pick(good), bid[good], ask[good])
        values[good] = found
        for index, note in zip(good.tolist(), notes, strict=True):
            problems[index] = note
    return Implied(values, tuple(problems))


def _solve(terms: Terms, bid: Array, ask: Array) -> tuple[Array, list[str]]:
    middle = (bid + ask) / 2
    low, high = np.full(len(middle), _LOWEST), np.full(len(middle), _HIGHEST)
    too_low = middle <= american_price(terms, low)
    too_high = middle >= american_price(terms, high)
    for _ in range(_HALVINGS):
        guess = (low + high) / 2
        above = american_price(terms, guess) > middle
        low, high = np.where(above, low, guess), np.where(above, guess, high)
    values = (low + high) / 2
    # How far the volatility moves when the price moves by half the spread.
    doubt = american_price(terms, values + _MAX_DOUBT) - middle < (ask - bid) / 2
    notes = [
        "the price is not above its exercise value"
        if a
        else "the price is too high"
        if b
        else "the spread is too wide to tell"
        if c
        else ""
        for a, b, c in zip(too_low.tolist(), too_high.tolist(), doubt.tolist(), strict=True)
    ]
    return np.where([bool(note) for note in notes], np.nan, values), notes


def at_the_money(spot: float, strikes: Sequence[tuple[float, float]]) -> float | None:
    """Between the nearest strike on each side of the price. Several values of one strike are averaged."""
    values: dict[float, list[float]] = {}
    for strike, volatility in strikes:
        if isfinite(volatility) and abs(strike / spot - 1) <= _FAR_STRIKE:
            values.setdefault(strike, []).append(volatility)
    known = {strike: sum(found) / len(found) for strike, found in values.items()}
    below = max((strike for strike in known if strike <= spot), default=-inf)
    above = min((strike for strike in known if strike >= spot), default=inf)
    if below not in known or above not in known:
        return None
    if above == below:
        return known[below]
    share = (spot - below) / (above - below)
    return known[below] + share * (known[above] - known[below])


def constant_maturity(by_days: Mapping[float, float], days: float) -> float | None:
    """Between the two expiries around `days`, in a straight line of total variance (volatility² x time)."""
    known = {d: v for d, v in by_days.items() if _SHORTEST_DAYS <= d <= _LONGEST_DAYS and isfinite(v)}
    near = max((d for d in known if d <= days), default=None)
    far = min((d for d in known if d >= days), default=None)
    if near is None or far is None:
        return None
    if near == far:
        return known[near]
    first, last = known[near] ** 2 * near, known[far] ** 2 * far
    if last < first:
        return None  # impossible for real prices, so a quote must be wrong
    return sqrt((first + (last - first) * (days - near) / (far - near)) / days)
