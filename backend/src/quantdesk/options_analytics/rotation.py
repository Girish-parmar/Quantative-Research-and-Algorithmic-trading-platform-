"""Relative rotation and "buy at low" (section 9 of the analytics specification).

The formula of the commercial charts is private. This is an open version, so its numbers differ.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import isnan

import numpy as np

from quantdesk.indicators.builtin import rolling
from quantdesk.indicators.models import Array
from quantdesk.options_analytics.seasonality import Summary, describe

AVERAGE_DAYS = 50
WINDOW = 252
CHANGE_DAYS = 10
NEEDED_DAYS = AVERAGE_DAYS + (WINDOW - 1) + CHANGE_DAYS + (WINDOW - 1)
STAYS = 3
HOLD_DAYS = 20
"""How long a past case is held when it is compared with the benchmark (my choice)."""


class Zone(StrEnum):
    LEADING = "Leading"
    WEAKENING = "Weakening"
    LAGGING = "Lagging"
    IMPROVING = "Improving"


@dataclass(frozen=True, slots=True)
class PastCases:
    """What happened after earlier cases, before costs. The past does not promise the future."""

    asset: Summary
    benchmark: Summary
    """Simply holding the benchmark over the same days."""
    difference: Summary


def zone_of(ratio: float, momentum: float) -> Zone | None:
    if isnan(ratio) or isnan(momentum):
        return None
    if ratio > 100:
        return Zone.LEADING if momentum > 100 else Zone.WEAKENING
    return Zone.IMPROVING if momentum > 100 else Zone.LAGGING


def rotate(asset: Array, benchmark: Array) -> tuple[Array, Array]:
    """Ratio and momentum for each day. Both price series are for the same days."""
    strength = asset / benchmark
    ratio = _score(strength / rolling(strength, AVERAGE_DAYS, np.mean))
    change = np.full(len(ratio), np.nan)
    change[CHANGE_DAYS:] = ratio[CHANGE_DAYS:] - ratio[: max(len(ratio) - CHANGE_DAYS, 0)]
    return ratio, _score(change)


def _score(values: Array) -> Array:
    """100 plus how many normal distances the value lies above its average of the last 252 days."""
    average = rolling(values, WINDOW, np.mean)
    spread = rolling(values, WINDOW, _deviation)
    usable = spread > 1e-12
    return np.where(usable, 100 + (values - average) / np.where(usable, spread, 1.0), np.nan)


def _deviation(windows: Array, axis: int) -> Array:
    return np.asarray(np.std(windows, axis=axis, ddof=1), dtype=np.float64)


def is_candidate(zones: Sequence[Zone | None]) -> bool:
    """True once: on the third close in a row in "improving", if it came from "lagging"."""
    return list(zones[-STAYS - 1 :]) == [Zone.LAGGING, *[Zone.IMPROVING] * STAYS]


def against_benchmark(zones: Sequence[Zone | None], asset: Array, benchmark: Array) -> PastCases:
    """Bought at the close after the signal, because the signal itself needs a finished close.

    A case that begins while another is held is left out, so no day counts twice.
    """
    held: list[tuple[float, float]] = []
    free_from = 0
    for index in range(len(zones)):
        start, end = index + 1, index + 1 + HOLD_DAYS
        if (
            index < free_from
            or end >= len(zones)
            or not is_candidate(zones[max(index - STAYS, 0) : index + 1])
        ):
            continue
        held.append((float(asset[end] / asset[start] - 1), float(benchmark[end] / benchmark[start] - 1)))
        free_from = end
    results = np.array(held, dtype=np.float64).reshape(-1, 2)
    return PastCases(
        describe(results[:, 0]), describe(results[:, 1]), describe(results[:, 0] - results[:, 1])
    )
