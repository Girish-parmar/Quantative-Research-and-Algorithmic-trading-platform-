"""Bars as arrays, and what an indicator is. These numbers are for research, so they may be inexact."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

import numpy as np

from quantdesk.core.domain import Bar
from quantdesk.indicators.errors import IndicatorError
from quantdesk.parameters.models import Space

type Array = np.ndarray[Any, np.dtype[np.float64]]
type Values = dict[str, Array]
"""One array per output, as long as the bars. NaN means that there is no value."""

COLUMNS = ("time", "open", "high", "low", "close", "volume")


@dataclass(frozen=True, slots=True, eq=False)
class Bars:
    """`time` is the start of each bar, in seconds since 1970 (UTC)."""

    time: np.ndarray[Any, np.dtype[Any]]
    open: Array
    high: Array
    low: Array
    close: Array
    volume: Array

    def __post_init__(self) -> None:
        if len({len(getattr(self, name)) for name in COLUMNS}) != 1:
            raise IndicatorError("The columns have different lengths.")
        if len(self.time) > 1 and not (np.diff(self.time) >= 0).all():
            raise IndicatorError("The bars are not in time order.")

    def __len__(self) -> int:
        return len(self.close)

    def first(self, count: int) -> "Bars":
        """A copy, so that nothing can reach the bars that follow."""
        return Bars(*(getattr(self, name)[:count].copy() for name in COLUMNS))

    @classmethod
    def of(cls, bars: Sequence[Bar]) -> "Bars":
        columns = [
            np.array([float(getattr(b, name)) for b in bars], dtype=np.float64) for name in COLUMNS[1:]
        ]
        return cls(np.array([b.start.timestamp() for b in bars], dtype=np.float64), *columns)


type Parameters = Mapping[str, int | Decimal | str | bool]


class Indicator(Protocol):
    """`compute` may use only the bars it is given."""

    @property
    def name(self) -> str: ...
    @property
    def version(self) -> str:
        """Changes whenever the same bars would give other values."""

    @property
    def title(self) -> str: ...
    @property
    def space(self) -> Space: ...
    @property
    def outputs(self) -> tuple[str, ...]: ...
    @property
    def warmup_bars(self) -> int:
        """Enough bars for a first value, whatever the parameters are."""

    def compute(self, bars: Bars, parameters: Parameters) -> Values: ...


class CustomKind(StrEnum):
    FORMULA = "formula"
    PYTHON = "python"


@dataclass(frozen=True, slots=True)
class Draft:
    """A custom indicator before it is checked and saved."""

    name: str
    kind: CustomKind
    text: str
    space: Space
    outputs: tuple[str, ...]
    warmup_bars: int


@dataclass(frozen=True, slots=True)
class CustomIndicator:
    """A saved version. It never changes; a new text makes a new version."""

    id: UUID
    version: int
    draft: Draft
    created_by: UUID
    created_at: datetime


@dataclass(frozen=True, slots=True)
class IndicatorInfo:
    name: str
    version: str
    title: str
    space: Space
    outputs: tuple[str, ...]
    warmup_bars: int
    custom: bool
