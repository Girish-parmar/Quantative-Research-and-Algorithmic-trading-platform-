"""Learns limits, averages and spreads from the past, and uses them only on later rows.

There is one way in: `Pipeline.fit(tables, until=...)`. It cuts the data itself, so a caller cannot
fit on later rows by mistake. A fitted pipeline cannot be made by hand, changed, or used on the
period it was fitted on.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np

from quantdesk.features.errors import FeatureError, FutureDataError
from quantdesk.features.models import FeatureTable
from quantdesk.indicators.models import Array

__all__ = ["FittedPipeline", "Pipeline"]

_KEY = object()


@dataclass(frozen=True, slots=True)
class _Column:
    """What was learned about one feature."""

    low: float
    high: float
    average: float
    spread: float


class FittedPipeline:
    __slots__ = ("__names", "__summary", "__until")

    def __init__(
        self, key: object, until: datetime, names: tuple[str, ...], summary: tuple[_Column, ...]
    ) -> None:
        if key is not _KEY:
            raise TypeError("Use Pipeline.fit to make a fitted pipeline.")
        self.__until, self.__names, self.__summary = until, names, summary

    @property
    def until(self) -> datetime:
        """The last moment of the data it was fitted on."""
        return self.__until

    @property
    def names(self) -> tuple[str, ...]:
        return self.__names

    @property
    def summary(self) -> tuple[_Column, ...]:
        return self.__summary

    def apply(self, table: FeatureTable) -> FeatureTable:
        """The rows after the fitted period, on the scale of the past."""
        if table.names != self.names:
            raise FeatureError("These are not the features it was fitted on.")
        later = table.after(self.until)
        if not later.known_at:
            raise FeatureError("There is nothing after the fitted period.")
        return self._scaled(later)

    def _scaled(self, table: FeatureTable) -> FeatureTable:
        return replace(table, values=_scale(table.values, self.summary))


def _scale(values: Array, summary: Sequence[_Column]) -> Array:
    low, high, average, spread = (
        np.array([getattr(column, name) for column in summary])
        for name in ("low", "high", "average", "spread")
    )
    return np.asarray((np.clip(values, low, high) - average) / spread)


@dataclass(frozen=True, slots=True)
class Pipeline:
    clip: float = 0.005
    """Values beyond this share at each end of the past are pulled back to that limit."""
    fewest: int = 30

    def fit(
        self, tables: Sequence[FeatureTable], *, until: datetime
    ) -> tuple[FittedPipeline, list[FeatureTable]]:
        """Learn from the rows known at `until`. Also gives those rows back, for training a model."""
        if until.utcoffset() is None:
            raise FeatureError("The time needs a time zone.")
        if not 0 <= self.clip < 0.5 or not tables or len({table.names for table in tables}) != 1:
            raise FeatureError("Give tables with the same features, and a clip share below one half.")
        if any(table.as_of < until for table in tables):
            raise FutureDataError("The data ends before the moment that was asked for.")
        past = [table.until(until) for table in tables]
        names = past[0].names
        together = np.concatenate([table.values for table in past])
        summary = tuple(self._learn(name, together[:, index]) for index, name in enumerate(names))
        fitted = FittedPipeline(_KEY, until, names, summary)
        return fitted, [replace(table, values=_scale(table.values, summary)) for table in past]

    def _learn(self, name: str, column: Array) -> _Column:
        known = column[np.isfinite(column)]
        if len(known) < self.fewest:
            raise FeatureError(
                f"{name}: there are only {len(known)} known values, and {self.fewest} are needed."
            )
        low, high = np.quantile(known, [self.clip, 1 - self.clip])
        clipped = np.clip(known, low, high)
        spread = float(clipped.std(ddof=1))
        if spread <= 1e-12 * max(1.0, float(np.abs(clipped).max())):
            raise FeatureError(f"{name}: the value never changes, so it says nothing.")
        # Without clipping there are no limits for later values either.
        limits = (float(low), float(high)) if self.clip else (-np.inf, np.inf)
        return _Column(*limits, float(clipped.mean()), spread)
