"""The answers that a model learns, each with the moment when it was known.

A signal is known when its bar has ended, and the order is filled at the open of the next bar. So every answer
starts at that open. Source of the barriers: Lopez de Prado, "Advances in Financial Machine Learning" (2018).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite

import numpy as np

from quantdesk.core.domain import Bar
from quantdesk.ml.errors import ModelInputError

type Array = np.ndarray[tuple[int, ...], np.dtype[np.float64]]
LONGEST = 252
USUAL = 21
"""The usual move of a day comes from this many days before (my choice)."""


class LabelKind(StrEnum):
    DIRECTION = "direction"
    """1 if the price is higher after `bars` bars, by more than `rise`."""
    BARRIER = "barrier"
    """1 if the price first reaches the upper of two barriers, 0 for the lower one. If it reaches none
    within `bars` bars, the last price decides."""


@dataclass(frozen=True, slots=True)
class LabelSpec:
    kind: LabelKind = LabelKind.DIRECTION
    bars: int = 5
    rise: float = 0.0
    """For the direction: how much it must rise, for example to pay the costs."""
    width: float = 1.0
    """For the barriers: how far away they are, in usual moves of so many bars."""

    def __post_init__(self) -> None:
        if not 1 <= self.bars <= LONGEST:
            raise ModelInputError(f"An answer may take between 1 and {LONGEST} bars.")
        if not (isfinite(self.rise) and abs(self.rise) < 1 and 0 < self.width <= 10):
            raise ModelInputError("The rise must be below 100%, and the width above 0 and at most 10.")


@dataclass(frozen=True, slots=True, eq=False)
class Answers:
    value: Array
    """1 or 0 for each bar. Not a number if it is not known yet."""
    known_at: Array
    """When, in seconds. Not a number if it is not known yet."""


def answers(bars: Sequence[Bar], spec: LabelSpec) -> Answers:
    value, known_at = np.full(len(bars), np.nan), np.full(len(bars), np.nan)
    first, high, low, close = (
        np.array([float(getattr(bar, name)) for bar in bars]) for name in ("open", "high", "low", "close")
    )
    usual = _usual_move(close) if spec.kind is LabelKind.BARRIER else np.zeros(len(bars))
    for place in range(len(bars) - spec.bars):
        begin, last = place + 1, place + spec.bars
        if spec.kind is LabelKind.DIRECTION:
            value[place], end = float(close[last] / first[begin] - 1 > spec.rise), last
        elif usual[place] > 0:
            away = spec.width * usual[place] * np.sqrt(spec.bars)
            value[place], end = _first_barrier(first[begin], away, high, low, close, begin, last)
        else:
            continue
        known_at[place] = bars[end].available_at.timestamp()
    return Answers(value, known_at)


def _usual_move(close: Array) -> Array:
    found, moves = np.zeros(len(close)), np.diff(np.log(close))
    for place in range(USUAL, len(close)):
        found[place] = moves[place - USUAL : place].std()
    return found


def _first_barrier(
    entry: float, away: float, high: Array, low: Array, close: Array, begin: int, last: int
) -> tuple[float, int]:
    """If one bar reaches both, nobody knows which came first. Then the worse one counts."""
    for place in range(begin, last + 1):
        if low[place] <= entry * (1 - away):
            return 0.0, place
        if high[place] >= entry * (1 + away):
            return 1.0, place
    return float(close[last] > entry), last
