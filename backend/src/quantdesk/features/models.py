"""What a feature is, and a table of them."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from quantdesk.features.errors import FeatureError
from quantdesk.history.models import Series
from quantdesk.indicators.models import Array

_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_MOST_BARS = 1000


class FeatureKind(StrEnum):
    INDICATOR = "indicator"
    RETURN = "return"
    """The natural logarithm of the price now against the price `bars` ago."""
    HISTORICAL_VOLATILITY = "historical_volatility"
    IMPLIED_VOLATILITY = "implied_volatility"
    DAYS_TO_EARNINGS = "days_to_earnings"


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    name: str
    kind: FeatureKind
    bars: int = 1
    lag: int = 0
    """Use the value of this many bars earlier."""
    indicator: str = ""
    version: str | None = None
    output: str = "value"
    parameters: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise FeatureError(f"'{self.name}' cannot be the name of a feature.")
        if not 1 <= self.bars <= _MOST_BARS or not 0 <= self.lag <= _MOST_BARS:
            raise FeatureError(f"{self.name}: bars must be 1 to {_MOST_BARS}, and lag 0 to {_MOST_BARS}.")
        if (self.kind is FeatureKind.INDICATOR) != bool(self.indicator):
            raise FeatureError(f"{self.name}: only an indicator feature names an indicator.")


@dataclass(frozen=True, slots=True)
class FeatureRequest:
    """`start` also fixes where averages begin, so keep it the same to repeat a result."""

    series: Series
    start: datetime
    specs: tuple[FeatureSpec, ...]
    version: UUID | None = None
    """The version of the prices. The newest one if it is left out."""

    def __post_init__(self) -> None:
        names = [spec.name for spec in self.specs]
        if not names or len(set(names)) != len(names):
            raise FeatureError("Name at least one feature, and each name once.")


@dataclass(frozen=True, slots=True, eq=False)
class FeatureTable:
    """One row for each bar. Every number in a row was known at `known_at`. NaN is a missing value."""

    instrument_id: UUID
    as_of: datetime
    known_at: tuple[datetime, ...]
    names: tuple[str, ...]
    values: Array
    data_hash: str
    version: UUID | None = None

    def __post_init__(self) -> None:
        if self.values.shape != (len(self.known_at), len(self.names)):
            raise FeatureError("The table does not have one number for each row and name.")
        if len(set(self.names)) != len(self.names):
            raise FeatureError("A name is used twice.")
        if any(later <= earlier for earlier, later in zip(self.known_at, self.known_at[1:], strict=False)):
            raise FeatureError("The rows are not in time order.")
        if self.known_at and self.known_at[-1] > self.as_of:
            raise FeatureError("The table has rows from after its own time.")
        values = self.values.copy()
        values.setflags(write=False)
        object.__setattr__(self, "values", values)

    def _rows(self, first: int, last: int) -> "FeatureTable":
        return replace(self, known_at=self.known_at[first:last], values=self.values[first:last])

    def until(self, moment: datetime) -> "FeatureTable":
        """The rows known at that moment."""
        return self._rows(0, sum(known <= moment for known in self.known_at))

    def after(self, moment: datetime) -> "FeatureTable":
        return self._rows(sum(known <= moment for known in self.known_at), len(self.known_at))


@dataclass(frozen=True, slots=True)
class FeatureSet:
    """A saved list of features. It never changes; another list makes a new version."""

    id: UUID
    name: str
    version: int
    specs: tuple[FeatureSpec, ...]
    created_by: UUID
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Leak:
    feature: str
    at: datetime
    """The first row where it shows."""
    reason: str
