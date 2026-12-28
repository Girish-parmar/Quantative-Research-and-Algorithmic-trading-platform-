"""Shows whether a good setting stands on a wide hill or on a needle. A needle is mostly luck."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from quantdesk.optimize.errors import OptimizeError
from quantdesk.optimize.search import choices
from quantdesk.parameters.models import ParameterType, ParameterValue, Space


@dataclass(frozen=True, slots=True)
class Tried:
    values: Mapping[str, ParameterValue]
    score: float | None
    """None if it failed or has too few trades."""


@dataclass(frozen=True, slots=True)
class Steadiness:
    """About the settings that were tried one step away from a setting."""

    neighbours: int
    better_than_zero: float | None
    """Which part of them has a score above zero. None without a neighbour."""
    lowest: float | None
    """None if one of them has no score."""


@dataclass(frozen=True, slots=True)
class Heatmap:
    across_name: str
    down_name: str
    across: tuple[ParameterValue, ...]
    down: tuple[ParameterValue, ...]
    cells: tuple[tuple[float | None, ...], ...]
    """One line for each value of `down`. None was not tried or has no score. Several give their middle."""


@dataclass(frozen=True, slots=True)
class Influence:
    name: str
    values: tuple[ParameterValue, ...]
    middles: tuple[float | None, ...]
    """The middle score of all attempts with each value."""
    spread: float
    """Between the best and the worst of these. A large one means that this parameter matters."""


def steadiness(space: Space, results: Sequence[Tried], centre: Tried) -> Steadiness:
    lines = {
        item.name: choices(item)
        for item in space.definitions
        if item.type in {ParameterType.INT, ParameterType.DECIMAL}
    }

    def is_beside(values: Mapping[str, ParameterValue]) -> bool:
        other = [name for name in values if values[name] != centre.values[name]]
        if len(other) != 1 or other[0] not in lines:
            return False
        line = lines[other[0]]
        return abs(line.index(values[other[0]]) - line.index(centre.values[other[0]])) == 1

    scores = [item.score for item in results if is_beside(item.values)]
    known = [score for score in scores if score is not None]
    if not scores:
        return Steadiness(0, None, None)
    good = sum(score > 0 for score in known) / len(scores)
    return Steadiness(len(scores), good, min(known) if len(known) == len(scores) else None)


def heatmap(space: Space, results: Sequence[Tried], across: str, down: str) -> Heatmap:
    names = {item.name for item in space.definitions}
    if across == down or not {across, down} <= names:
        raise OptimizeError("Choose two different parameters of this strategy.")
    order = {item.name: choices(item) for item in space.definitions}
    seen = {name: {item.values[name] for item in results} for name in (across, down)}
    columns, rows = (tuple(value for value in order[name] if value in seen[name]) for name in (across, down))
    cells = tuple(
        tuple(
            _middle([item for item in results if (item.values[across], item.values[down]) == (x, y)])
            for x in columns
        )
        for y in rows
    )
    return Heatmap(across, down, columns, rows, cells)


def influence(results: Sequence[Tried], names: Sequence[str]) -> tuple[Influence, ...]:
    found = []
    for name in names:
        values = tuple(dict.fromkeys(item.values[name] for item in results))
        if not isinstance(values[0], str):
            values = tuple(sorted(values, key=lambda value: float(value)))
        middles = tuple(_middle([item for item in results if item.values[name] == value]) for value in values)
        known = [score for score in middles if score is not None]
        found.append(Influence(name, values, middles, max(known) - min(known) if known else 0.0))
    return tuple(found)


def _middle(items: Sequence[Tried]) -> float | None:
    known = [item.score for item in items if item.score is not None]
    return median(known) if known else None
