"""Chooses which settings are tried next: all of them, some by chance, or those that look promising."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal
from enum import StrEnum
from itertools import product
from math import erf, exp, pi, prod, sqrt

import numpy as np

from quantdesk.optimize.errors import OptimizeError
from quantdesk.parameters.models import Definition, ParameterType, ParameterValue, Space

type Values = dict[str, ParameterValue]
type Search = Callable[[Sequence[Values], Sequence[float | None]], Values | None]
"""Gets what was tried and how good it was, and gives the next one. None ends the search."""
type _Array = np.ndarray[tuple[int, ...], np.dtype[np.float64]]

MOST_TRIALS = 500
"""More attempts find more luck, not more edge (my choice)."""
_FIRST = 8
"""Tries by chance before the clever search has something to learn from."""
_POOL = 400
_NEAR = 0.25
_NOISE = 1e-3


class Method(StrEnum):
    GRID = "grid"
    RANDOM = "random"
    BAYES = "bayes"


def choices(item: Definition) -> tuple[ParameterValue, ...]:
    if item.type is ParameterType.SWITCH:
        return (False, True)
    if item.type is ParameterType.CHOICE:
        return item.choices
    low, high, step = (Decimal(value or 0) for value in (item.min, item.max, item.step))
    values = (low + step * number for number in range(int((high - low) / step) + 1))
    return tuple(int(value) if item.type is ParameterType.INT else value for value in values)


def _wanted(space: Space, names: Sequence[str]) -> list[Definition]:
    known = {item.name: item for item in space.definitions}
    if not names:
        raise OptimizeError("Choose at least one parameter.")
    for name in names:
        if name not in known:
            raise OptimizeError(f"There is no parameter {name}.")
        if names.count(name) > 1:
            raise OptimizeError(f"{name} is there twice.")
    return [known[name] for name in names]


def count_all(space: Space, names: Sequence[str]) -> int:
    return prod(len(choices(item)) for item in _wanted(space, names))


def proposals(
    method: Method,
    space: Space,
    fixed: Mapping[str, ParameterValue],
    names: Sequence[str],
    count: int,
    seed: int,
) -> Search:
    """At most `count` settings. The other parameters keep their value from `fixed`."""
    if not 2 <= count <= MOST_TRIALS:
        raise OptimizeError(f"The number of attempts must be between 2 and {MOST_TRIALS}.")
    lines = {item.name: choices(item) for item in _wanted(space, names)}
    for name, line in lines.items():
        if len(line) < 2:
            raise OptimizeError(f"{name} has only one value.")
    everything = prod(map(len, lines.values()))
    if method is Method.GRID:
        if everything > count:
            raise OptimizeError(
                f"There are {everything} settings, but only {count} attempts. Use fewer parameters, larger "
                "steps or another search."
            )
        return _one_after_the_other({**fixed, **values} for values in _product(lines))
    by_chance = _by_chance(lines, seed)
    limit = min(count, everything)

    def next_one(tried: Sequence[Values], scores: Sequence[float | None]) -> Values | None:
        if len(tried) >= limit:
            return None
        known = {_key(item, names) for item in tried}
        fresh = (item for item in by_chance if _key(item, names) not in known)
        if method is Method.RANDOM or sum(score is not None for score in scores) < _FIRST:
            return {**fixed, **next(fresh)}
        pool = [next(fresh) for _ in range(min(_POOL, everything - len(known)))]
        return {**fixed, **_promising(lines, tried, scores, pool)}

    return next_one


def _key(values: Mapping[str, ParameterValue], names: Sequence[str]) -> tuple[ParameterValue, ...]:
    return tuple(values[name] for name in names)


def _product(lines: Mapping[str, Sequence[ParameterValue]]) -> Iterator[Values]:
    for found in product(*lines.values()):
        yield dict(zip(lines, found, strict=True))


def _one_after_the_other(items: Iterator[Values]) -> Search:
    return lambda _tried, _scores: next(items, None)


def _by_chance(lines: Mapping[str, Sequence[ParameterValue]], seed: int) -> Iterator[Values]:
    """Never ends, and repeats itself."""
    random = np.random.default_rng(seed)
    while True:
        yield {name: line[int(random.integers(len(line)))] for name, line in lines.items()}


def _promising(
    lines: Mapping[str, Sequence[ParameterValue]], tried: Sequence[Values], scores: Sequence[float | None],
    pool: Sequence[Values],
) -> Values:  # fmt: skip
    """A Gaussian process guesses the score of each setting in the pool and how unsure it is. The one with the
    largest expected improvement is next. A failed one counts like the worst that was seen."""
    seen = [score for score in scores if score is not None]
    line = np.array([min(seen) if score is None else score for score in scores], dtype=np.float64)
    spread = float(line.std()) or 1.0
    line = (line - line.mean()) / spread
    known, new = _places(lines, tried), _places(lines, pool)
    inside = _alike(known, known) + _NOISE * np.eye(len(known))
    across = _alike(new, known)
    guess = across @ np.linalg.solve(inside, line)
    unsure = np.sqrt(np.maximum(1 - np.sum(across * np.linalg.solve(inside, across.T).T, axis=1), 1e-12))
    best = float(line.max())
    gains = [_improvement(float(mean), float(error), best) for mean, error in zip(guess, unsure, strict=True)]
    return pool[int(np.argmax(gains))]


def _improvement(mean: float, error: float, best: float) -> float:
    z = (mean - best) / error
    return (mean - best) * (1 + erf(z / sqrt(2))) / 2 + error * exp(-z * z / 2) / sqrt(2 * pi)


def _places(lines: Mapping[str, Sequence[ParameterValue]], items: Sequence[Values]) -> _Array:
    """Numbers go from 0 to 1. Each choice of a list has its own column, because a list has no order."""
    columns = []
    for name, line in lines.items():
        if isinstance(line[0], str):
            columns += [[float(item[name] == one) * _NEAR for item in items] for one in line]
        else:
            columns.append([line.index(item[name]) / (len(line) - 1) for item in items])
    return np.array(columns, dtype=np.float64).T


def _alike(one: _Array, two: _Array) -> _Array:
    distance = ((one[:, None, :] - two[None, :, :]) ** 2).sum(axis=2)
    found: _Array = np.exp(-distance / (2 * _NEAR**2))
    return found
