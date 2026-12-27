"""Past prices before and after the checks."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

import numpy as np

from quantdesk.core.domain import Bar, Timeframe


@dataclass(frozen=True, slots=True)
class RawBar:
    """As it came from outside. It may be wrong in every way, so it is not a `Bar` yet."""

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def checked(self, instrument_id: UUID) -> Bar:
        """A bar is known when it ends."""
        prices = (self.open, self.high, self.low, self.close)
        return Bar(instrument_id, self.start, self.end, self.end, *prices, self.volume)


class Adjustment(StrEnum):
    """What the source already changed in its prices. Different kinds are never mixed."""

    RAW = "raw"
    SPLIT = "split"
    ALL = "all"


@dataclass(frozen=True, slots=True)
class Series:
    instrument_id: UUID
    timeframe: Timeframe
    source: str
    adjustment: Adjustment


@dataclass(frozen=True, slots=True)
class Incoming:
    """One download or file, with the original bytes it was read from."""

    series: Series
    start: datetime
    end: datetime
    bars: tuple[RawBar, ...]
    originals: tuple[tuple[bytes, str], ...]


@dataclass(frozen=True, slots=True)
class Fetched:
    """What a source sent, and the untouched replies it was read from."""

    bars: tuple[RawBar, ...]
    originals: tuple[tuple[bytes, str], ...]


class Severity(StrEnum):
    ERROR = "error"
    """Never accepted."""
    SUSPICIOUS = "suspicious"
    """Accepted only with a written reason, because it can be real."""
    NOTICE = "notice"
    """Accepted and reported."""


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    severity: Severity
    count: int
    first_at: datetime
    detail: str


@dataclass(frozen=True, slots=True)
class StoredFile:
    path: str
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class Batch:
    """A version of the data. Reading "as of batch N" uses every accepted batch up to N."""

    id: UUID
    series: Series
    start: datetime
    end: datetime
    accepted: bool
    accept_reason: str
    findings: tuple[Finding, ...]
    bar_count: int
    created_at: datetime


@dataclass(frozen=True, slots=True, eq=False)
class Columns:
    """The bars of one instrument as plain numbers, for research on many instruments at once."""

    start: np.ndarray[Any, np.dtype[np.float64]]
    """In seconds since 1970 (UTC)."""
    open: np.ndarray[Any, np.dtype[np.float64]]
    high: np.ndarray[Any, np.dtype[np.float64]]
    low: np.ndarray[Any, np.dtype[np.float64]]
    close: np.ndarray[Any, np.dtype[np.float64]]
    volume: np.ndarray[Any, np.dtype[np.float64]]


@dataclass(frozen=True, slots=True)
class BarSet:
    series: Series
    as_of: datetime
    bars: tuple[Bar, ...]
    version: UUID
    data_hash: str
    """The same bars always give the same hash. A result is stored together with it."""
    missing: int
    """Bars that the calendar expects and the source did not have."""


class DownloadState(StrEnum):
    ACTIVE = "active"
    """Waiting or running."""
    STOPPED = "stopped"
    FAILED = "failed"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class Download:
    """Works in time order, part by part. After a stop it continues at `done_until`."""

    id: UUID
    instrument_id: UUID
    timeframe: Timeframe
    source: str
    start: datetime
    end: datetime
    done_until: datetime
    state: DownloadState
    missing: int
    """Bars that the calendar expects and the source did not have."""
    refused: int
    """Parts that failed the data checks."""
    problem: str
    created_at: datetime
