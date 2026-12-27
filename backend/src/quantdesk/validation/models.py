"""A wish for a check, the attempts behind it, and the verdict."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantdesk.backtest.models import Asked, Setup
from quantdesk.performance.models import Metrics, TradeStats
from quantdesk.validation.gates import Gate
from quantdesk.validation.statistics import Outcomes, Overfitting


class Purpose(StrEnum):
    CHECK = "check"
    """All pass marks, on prices that research may see."""
    FINAL = "final"
    """Once, on prices that nobody has used before."""


@dataclass(frozen=True, slots=True)
class Wish:
    setup: Setup
    purpose: Purpose = Purpose.CHECK
    check_id: UUID | None = None
    """The check that was passed before the final test."""


@dataclass(frozen=True, slots=True)
class CostLine:
    multiple: Decimal
    total_return: float | None
    sharpe: float | None


@dataclass(frozen=True, slots=True)
class Beside:
    """The same rules with one number a step higher or lower."""

    values: Mapping[str, object]
    total_return: float | None
    problem: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    passed: bool
    gates: tuple[Gate, ...]
    marks_hash: str
    """The pass marks that were used."""
    values: str
    """Of all parameters, always written in the same way."""
    trials: int
    """All attempts with this strategy until now, also failed ones."""
    metrics: Metrics
    trades: TradeStats
    benchmark: Metrics
    costs: tuple[CostLine, ...]
    fees: Decimal
    slippage: Decimal
    borrowing: Decimal
    beside: tuple[Beside, ...]
    overfitting: Overfitting | None
    outcomes: Outcomes | None
    data: Mapping[str, str]
    notes: tuple[str, ...]


Validation = Asked[Wish, Verdict]


@dataclass(frozen=True, slots=True)
class Subject:
    """What a check has to know about a strategy version."""

    strategy_id: UUID
    rules: str
    """A fingerprint without names and without the values of parameters. A copy of a strategy has the same."""
    symbols: tuple[UUID, ...]
    values: str
    beside: tuple[Mapping[str, object], ...]
    models_until: date | None = None
    """The last day that a model in the rules has learned from."""


class TrialState(StrEnum):
    BEGUN = "begun"
    """It still runs, or it was stopped, or it broke. It counts in any case."""
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Trial:
    id: UUID
    strategy_id: UUID
    version_id: UUID
    fingerprint: str
    """Of everything that makes it another attempt. A repeated test is the same attempt."""
    values: str
    start: date
    end: date
    kind: str
    source_id: UUID
    """The backtest, check or search that made it."""
    code_version: str
    begun_at: datetime
    state: TrialState = TrialState.BEGUN
    problem: str = ""
    trades: int | None = None
    total_return: float | None = None
    sharpe: float | None = None
    """For one day."""
    returns: Mapping[date, float] | None = None
    data: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class FinalPeriod:
    """The days that are kept away from all research with one strategy."""

    strategy_id: UUID
    first_day: date
    last_day: date
    made_at: datetime
    used_by: UUID | None = None
    used_at: datetime | None = None
