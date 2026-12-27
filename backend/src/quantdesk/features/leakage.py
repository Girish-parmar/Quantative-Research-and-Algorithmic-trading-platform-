"""Finds features that use the future."""

from collections.abc import Awaitable, Callable
from datetime import datetime

import numpy as np

from quantdesk.features.models import FeatureTable, Leak
from quantdesk.indicators.models import Array

type Build = Callable[[datetime], Awaitable[FeatureTable]]

_CUTS = 20
_TOO_GOOD = 0.5
_FEWEST_ROWS = 100


async def find_leaks(build: Build, full: FeatureTable, cuts: int = _CUTS) -> list[Leak]:
    """Build the table again as it was at earlier moments. Every row must be the same as now."""
    rows = len(full.known_at)
    places = sorted({int(place) for place in np.linspace(1, rows - 1, cuts)}) if rows > 1 else []
    found: dict[str, Leak] = {}
    for place in places:
        moment = full.known_at[place - 1]
        cut = await build(moment)
        if cut.known_at != full.known_at[:place]:
            found.setdefault("", Leak("every feature", moment, "a row was added or removed later"))
            continue
        same = np.isclose(cut.values, full.values[:place], rtol=1e-9, atol=1e-12, equal_nan=True)
        for column in np.flatnonzero(~same.all(axis=0)).tolist():
            row = int(np.flatnonzero(~same[:, column])[0])
            name = full.names[column]
            leak = Leak(name, full.known_at[row], "the value changes when later data is added")
            if name not in found or leak.at < found[name].at:
                found[name] = leak
    return list(found.values())


def _ranks(values: Array) -> Array:
    ranks: Array = np.argsort(np.argsort(values)).astype(np.float64)
    return ranks


def too_good(table: FeatureTable, close: Array) -> list[Leak]:
    """Features that follow the next price change so closely that they probably contain it.

    Cutting the data cannot find these: the value was already wrong when it arrived.
    """
    after = np.append(np.diff(np.log(close)), np.nan)
    leaks = []
    for name, column in zip(table.names, table.values.T, strict=True):
        known = np.isfinite(column) & np.isfinite(after)
        if known.sum() < _FEWEST_ROWS or np.ptp(column[known]) == 0:
            continue
        link = float(np.corrcoef(_ranks(column[known]), _ranks(after[known]))[0, 1])
        if abs(link) > _TOO_GOOD:
            at = table.known_at[int(np.flatnonzero(known)[0])]
            leaks.append(Leak(name, at, f"it follows the next price change too closely ({link:+.2f})"))
    return leaks
