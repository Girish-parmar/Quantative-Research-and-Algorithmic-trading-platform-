"""Five ways to divide money. None of them guesses future returns, because such guesses are mostly noise.

Sources: Ledoit and Wolf, "A Well-Conditioned Estimator for Large-Dimensional Covariance Matrices" (2004);
Spinu, "An Algorithm for Computing Risk Parity Weights" (2013); Lopez de Prado, "Building Diversified
Portfolios that Outperform Out of Sample" (2016).
"""

from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from quantdesk.portfolio_opt.errors import PortfolioPlanError

type Array = np.ndarray[tuple[int, ...], np.dtype[np.float64]]
_TINY = 1e-12
_ROUNDS = 2_000


class Method(StrEnum):
    EQUAL = "equal"
    INVERSE_VOLATILITY = "inverse_volatility"
    MINIMUM_VARIANCE = "minimum_variance"
    RISK_PARITY = "risk_parity"
    HRP = "hrp"


@dataclass(frozen=True, slots=True)
class Limits:
    each: float
    """The largest part of the money for one item."""
    total: float
    """The largest part for all of them. The rest stays cash."""

    def __post_init__(self) -> None:
        if not (0 < self.each <= 1 and 0 < self.total <= 1):
            raise PortfolioPlanError("A limit must be above 0% and at most 100%.")


def weights(method: Method, table: Array, limits: Limits) -> Array:
    """One line of returns for each day and one column for each item."""
    count = table.shape[1]
    if method is Method.EQUAL:
        return fill(np.ones(count), limits)
    if (table.std(axis=0) <= _TINY).any():
        raise PortfolioPlanError("One of them never moves, so its risk is not known.")
    spread = covariance(table)
    if method is Method.INVERSE_VOLATILITY:
        return fill(1 / np.sqrt(np.diag(spread)), limits)
    if method is Method.RISK_PARITY:
        return fill(_risk_parity(spread), limits)
    if method is Method.HRP:
        return fill(_hrp(spread), limits)
    return _minimum_variance(spread, limits)


def fill(raw: Array, limits: Limits) -> Array:
    """Keep the proportions of `raw`. What is above the limit of one item goes to the others."""
    goal, count = min(limits.total, len(raw) * limits.each), len(raw)
    found, is_full = np.zeros(count), np.zeros(count, dtype=bool)
    while not is_full.all():
        open_part = np.where(is_full, 0.0, raw)
        found = np.where(
            is_full, limits.each, open_part / open_part.sum() * (goal - limits.each * is_full.sum())
        )
        above = ~is_full & (found >= limits.each)
        if not above.any():
            return found
        is_full |= above
    return np.full(count, limits.each)


def covariance(table: Array) -> Array:
    """Pulled towards equal and independent items, more so with few days. It can always be inverted."""
    days, count = table.shape
    line = table - table.mean(axis=0)
    sample = line.T @ line / days
    middle = float(np.trace(sample)) / count
    target = middle * np.eye(count)
    distance = float(((sample - target) ** 2).sum())
    squares = (line**2).sum(axis=1)
    noise = float((squares**2).sum() / days - (sample**2).sum()) / days
    part = min(max(noise / distance, 0.0), 1.0) if distance > 0 else 1.0
    found: Array = part * target + (1 - part) * sample
    return found


def risk_shares(found: Array, spread: Array) -> Array:
    """Which part of the whole risk comes from each item."""
    each: Array = found * (spread @ found)
    total = float(each.sum())
    return each / total if total > 0 else np.full(len(found), 1 / len(found))


def _risk_parity(spread: Array) -> Array:
    """One item after the other gets the weight that gives it an equal part of the risk."""
    moves: Array = np.sqrt(np.diag(spread))
    alike = spread / np.outer(moves, moves)
    count = len(moves)
    found: Array = np.full(count, 1 / np.sqrt(alike.sum()))
    for _ in range(_ROUNDS):
        before = found.copy()
        for place in range(count):
            others = float(alike[place] @ found) - found[place]
            found[place] = (-others + np.sqrt(others**2 + 4 / count)) / 2
        if np.abs(found - before).max() < _TINY:
            break
    result: Array = found / moves
    return result


def _minimum_variance(spread: Array, limits: Limits) -> Array:
    """Small steps downhill, each one brought back inside the limits."""
    count = len(spread)
    goal = min(limits.total, count * limits.each)
    step = 1 / float(np.linalg.eigvalsh(spread)[-1])
    found: Array = np.full(count, goal / count)
    ahead: Array = found
    speed = 1.0
    for _ in range(_ROUNDS):
        new = _inside(ahead - step * (spread @ ahead), limits.each, goal)
        faster = (1 + np.sqrt(1 + 4 * speed**2)) / 2
        ahead = new + (speed - 1) / faster * (new - found)
        is_done = np.abs(new - found).max() < _TINY
        found, speed = new, faster
        if is_done:
            break
    return found


def _inside(line: Array, each: float, goal: float) -> Array:
    """The nearest weights between zero and `each` that add up to `goal`."""
    low, high = float(line.min()) - each, float(line.max())
    for _ in range(100):
        middle = (low + high) / 2
        if np.clip(line - middle, 0, each).sum() > goal:
            low = middle
        else:
            high = middle
    found: Array = np.clip(line - high, 0, each)
    return found


def _hrp(spread: Array) -> Array:
    """Put similar items beside each other, and divide the money again and again between two halves."""
    moves = np.sqrt(np.diag(spread))
    alike = np.clip(spread / np.outer(moves, moves), -1, 1)
    distance = np.sqrt((1 - alike) / 2)
    order = _neighbours_together(np.sqrt(((distance[:, None, :] - distance[None, :, :]) ** 2).sum(axis=2)))
    found = np.ones(len(moves))
    waiting = [order]
    while waiting:
        group = waiting.pop()
        if len(group) < 2:
            continue
        left, right = group[: len(group) // 2], group[len(group) // 2 :]
        one, two = _group_variance(spread, left), _group_variance(spread, right)
        found[left] *= two / (one + two)
        found[right] *= one / (one + two)
        waiting += [left, right]
    return found


def _group_variance(spread: Array, group: list[int]) -> float:
    inside = spread[np.ix_(group, group)]
    share = 1 / np.diag(inside)
    share = share / share.sum()
    return float(share @ inside @ share)


def _neighbours_together(distance: Array) -> list[int]:
    """Join the two nearest groups until one is left (single linkage)."""
    groups = [[place] for place in range(len(distance))]
    between = distance.copy()
    np.fill_diagonal(between, np.inf)
    while len(groups) > 1:
        one, two = sorted(map(int, np.unravel_index(int(between.argmin()), between.shape)))
        groups[one] += groups.pop(two)
        nearest = np.minimum(between[one], between[two])
        between[one], between[:, one] = nearest, nearest
        between[one, one] = np.inf
        between = np.delete(np.delete(between, two, axis=0), two, axis=1)
    return groups[0]
