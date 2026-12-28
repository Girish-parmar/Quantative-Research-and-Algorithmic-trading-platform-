"""How likely a good result is only luck.

Sources: Bailey and Lopez de Prado, "The Sharpe Ratio Efficient Frontier" (2012) and "The Deflated Sharpe
Ratio" (2014); Bailey, Borwein, Lopez de Prado and Zhu, "The Probability of Backtest Overfitting" (2015).
A Sharpe ratio is always for one day here, not for one year.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from math import e, sqrt
from statistics import NormalDist

import numpy as np

from quantdesk.validation.errors import ValidationError

type Array = np.ndarray[tuple[int, ...], np.dtype[np.float64]]

_NORMAL = NormalDist()
_EULER = 0.5772156649015329
_TINY = 1e-12
FEWEST_DAYS = 30
"""My choice. Skewness and kurtosis of fewer days mean nothing."""
BLOCKS = 12
"""For the overfitting probability: 924 ways to choose half of them (my choice)."""
FEWEST_IN_BLOCK = 5
DRAWS = 2_000


def sharpe(returns: Sequence[float] | Array) -> float:
    """For one day. A line that never moves has none, so it counts as zero."""
    line = np.asarray(returns, dtype=np.float64)
    if len(line) < 2:
        return 0.0
    spread = float(line.std(ddof=1))
    return float(line.mean()) / spread if spread > _TINY else 0.0


def probability_above(returns: Sequence[float], goal: float) -> float | None:
    """How sure it is that the true Sharpe ratio is above `goal`, also for days that are not normal."""
    line = np.asarray(returns, dtype=np.float64)
    count, found = len(line), sharpe(returns)
    if count < FEWEST_DAYS or float(line.std()) <= _TINY:
        return None
    z = (line - line.mean()) / line.std()
    return sureness(found, goal, count, float((z**3).mean()), float((z**4).mean()))


def sureness(found: float, goal: float, count: int, skew: float, kurtosis: float) -> float | None:
    """The probabilistic Sharpe ratio of the paper. Normal days have a skewness of 0 and a kurtosis of 3."""
    spread = 1 - skew * found + (kurtosis - 1) / 4 * found**2
    if spread <= 0:
        return None
    return _NORMAL.cdf((found - goal) * sqrt(count - 1) / sqrt(spread))


def best_of_luck(trials: int, variance: float) -> float:
    """The best Sharpe ratio that this many trials without any edge give on average."""
    if trials < 1 or variance < 0:
        raise ValidationError("There must be at least one trial.")
    if trials == 1:
        return 0.0
    high, higher = _NORMAL.inv_cdf(1 - 1 / trials), _NORMAL.inv_cdf(1 - 1 / (trials * e))
    return sqrt(variance) * ((1 - _EULER) * high + _EULER * higher)


def deflated(returns: Sequence[float], trials: int, sharpes: Sequence[float]) -> float | None:
    """How sure it is that the result is better than the best of `trials` without an edge.

    `trials` counts all of them, also those that failed and have no Sharpe ratio. Their spread is never taken
    as smaller than chance alone makes it, because trials that are alike would make it too small (my choice).
    """
    if len(returns) < FEWEST_DAYS:
        return None
    if trials < len(sharpes):
        raise ValidationError("There are more results than trials.")
    chance = 1 / (len(returns) - 1)
    variance = max(float(np.var(np.asarray(sharpes), ddof=1)), chance) if len(sharpes) > 1 else chance
    return probability_above(returns, best_of_luck(trials, variance))


@dataclass(frozen=True, slots=True)
class Overfitting:
    probability: float
    """How often the best one of the first half was in the worse half afterwards and also earned nothing."""
    by_rank: float
    """How often it was in the worse half afterwards. This is the number of the paper."""
    trials: int


def overfitting(table: Array, blocks: int = BLOCKS) -> Overfitting | None:
    """One line for each day and one column for each trial. Every way to halve the blocks counts.

    When several settings are equally good, the best one is in the worse half about every second time, and
    nothing is wrong. So only a choice that also earns nothing counts for `probability` (my choice).
    """
    days, trials = table.shape
    if trials < 2 or days < blocks * FEWEST_IN_BLOCK:
        return None
    parts = np.array_split(table, blocks)
    sums = np.array([part.sum(axis=0) for part in parts])
    squares = np.array([(part**2).sum(axis=0) for part in parts])
    sizes = np.array([len(part) for part in parts], dtype=np.float64)
    below = lost = 0
    halves = list(combinations(range(blocks), blocks // 2))
    for half in halves:
        chosen = np.zeros(blocks, dtype=bool)
        chosen[list(half)] = True
        before = _sharpes(sums[chosen], squares[chosen], sizes[chosen])
        after = _sharpes(sums[~chosen], squares[~chosen], sizes[~chosen])
        best = int(before.argmax())
        rank = (np.sum(after < after[best]) + (np.sum(after == after[best]) + 1) / 2) / (trials + 1)
        if rank <= 0.5:
            below += 1
            lost += bool(after[best] <= 0)
    return Overfitting(lost / len(halves), below / len(halves), trials)


def _sharpes(sums: Array, squares: Array, sizes: Array) -> Array:
    count = float(sizes.sum())
    mean = sums.sum(axis=0) / count
    spread = np.sqrt(np.maximum(squares.sum(axis=0) / count - mean**2, 0))
    found: Array = np.divide(mean, spread, out=np.zeros_like(mean), where=spread > _TINY)
    return found


@dataclass(frozen=True, slots=True)
class Range:
    low: float
    middle: float
    high: float


@dataclass(frozen=True, slots=True)
class Outcomes:
    """What could have happened with the same kind of days in another order. 90% are between low and high."""

    total_return: Range
    sharpe: Range
    largest_fall: Range
    loses: float
    """The part of all draws that ends with a loss."""


def outcomes(returns: Sequence[float], *, seed: int = 0, draws: int = DRAWS) -> Outcomes | None:
    """Draws blocks of days that follow each other, because one day depends on the day before."""
    line = np.asarray(returns, dtype=np.float64)
    count = len(line)
    if count < FEWEST_DAYS:
        return None
    length = max(round(count ** (1 / 3)), 5)
    random = np.random.default_rng(seed)
    starts = random.integers(0, count, size=(draws, -(-count // length)))
    places = (starts[:, :, None] + np.arange(length)).reshape(draws, -1)[:, :count] % count
    drawn = line[places]
    growth = np.cumprod(1 + drawn, axis=1)
    peaks = np.maximum(np.maximum.accumulate(growth, axis=1), 1)
    total = growth[:, -1] - 1
    spread = drawn.std(axis=1, ddof=1)
    each = np.divide(drawn.mean(axis=1), spread, out=np.zeros(draws), where=spread > _TINY)
    return Outcomes(
        _range(total), _range(each), _range((1 - growth / peaks).max(axis=1)), float((total < 0).mean())
    )


def _range(values: Array) -> Range:
    low, middle, high = np.percentile(values, [5, 50, 95])
    return Range(float(low), float(middle), float(high))


def table_of[K](lines: Sequence[Mapping[K, float]], days: Sequence[K]) -> Array:
    """The returns of all trials that know every one of these days."""
    columns = [[line[day] for day in days] for line in lines if all(day in line for day in days)]
    return np.array(columns, dtype=np.float64).T if columns else np.empty((len(days), 0))
