"""Saved scans and their results."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from quantdesk.core.domain import Timeframe
from quantdesk.parameters.models import ParameterValue, Space
from quantdesk.scanner.conditions import (
    Answer,
    Condition,
    Number,
    Operand,
    bind,
    bind_operand,
)
from quantdesk.scanner.errors import ScanError

TIME_BUDGET = timedelta(seconds=10)
"""For one scan of 500 instruments (my choice). What is not finished by then is named, not hidden."""
MAX_INSTRUMENTS = 1000
PRICES = ("raw", "split", "all")


@dataclass(frozen=True, slots=True)
class ScanDraft:
    name: str
    condition: Condition
    rank_by: Operand | None
    highest_first: bool
    instrument_ids: tuple[UUID, ...]
    timeframe: Timeframe
    source: str
    prices: str
    """What the source already changed in its prices: raw, split or all."""
    space: Space
    values: Mapping[str, ParameterValue]

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.source.strip():
            raise ScanError("The scan and its source of prices need a name.")
        if not 0 < len(self.instrument_ids) <= MAX_INSTRUMENTS:
            raise ScanError(f"Choose from 1 to {MAX_INSTRUMENTS} instruments.")
        if len(set(self.instrument_ids)) != len(self.instrument_ids):
            raise ScanError("An instrument is in the list twice.")
        if self.prices not in PRICES:
            raise ScanError(f"Prices are one of: {', '.join(PRICES)}.")
        if self.rank_by is not None and isinstance(self.rank_by, Number):
            raise ScanError("A number is the same for all. Rank by a price, indicator or measure.")


@dataclass(frozen=True, slots=True)
class Scan:
    """One saved version. It never changes."""

    id: UUID
    version: int
    draft: ScanDraft
    condition_text: str
    """The conditions as they are stored, with the version of every indicator."""
    created_by: UUID
    created_at: datetime

    @property
    def bound_condition(self) -> Condition:
        return bind(self.draft.condition, self.draft.values)

    @property
    def bound_rank(self) -> Operand | None:
        rank = self.draft.rank_by
        return None if rank is None else bind_operand(rank, self.draft.values)


@dataclass(frozen=True, slots=True)
class ScanResult:
    scan_id: UUID
    as_of: datetime
    matches: tuple[Answer, ...]
    """In order of rank. One without a rank value comes last."""
    others: tuple[Answer, ...]
    """Not met, or unknown with a reason."""
    unfinished: tuple[UUID, ...]
    """The time was over before these were looked at."""
    seconds: float
