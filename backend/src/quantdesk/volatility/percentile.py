"""Where today's value lies among the past ones."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite

import numpy as np

WINDOW = 252
FEWEST = 126


@dataclass(frozen=True, slots=True)
class Place:
    percentile: float
    """The share of past values below today's, from 0 to 1."""
    rank: float
    """0 is the lowest past value and 1 the highest. Today can lie outside."""
    lowest: float
    median: float
    highest: float
    count: int


def place(past: Sequence[float], today: float) -> Place | None:
    """`past` is in time order and does not include today. Missing values are left out, not counted."""
    known = np.array([value for value in past if isfinite(value)][-WINDOW:], dtype=np.float64)
    if len(known) < FEWEST or not isfinite(today):
        return None
    lowest, highest = float(known.min()), float(known.max())
    if lowest == highest:
        return None
    return Place(
        percentile=float(np.mean(known < today)),
        rank=(today - lowest) / (highest - lowest),
        lowest=lowest,
        median=float(np.median(known)),
        highest=highest,
        count=len(known),
    )
