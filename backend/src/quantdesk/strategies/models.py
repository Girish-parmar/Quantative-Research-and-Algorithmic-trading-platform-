"""Versions, what is known at one moment, and the steps that follow from it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import IntEnum, StrEnum
from uuid import UUID

from quantdesk.core.domain import Mode, Side, Timeframe
from quantdesk.scanner.conditions import Checked, Condition
from quantdesk.sizing.models import Method
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.schema import Adjustment, Document, RuleSet, Values


@dataclass(frozen=True, slots=True)
class Version:
    """It never changes. A change of the strategy is a new version, which begins as a draft."""

    id: UUID
    strategy_id: UUID
    number: int
    document: Document
    content_hash: str
    instrument_ids: tuple[UUID, ...]
    """In the order of the universe, as the symbols were when it was saved."""
    created_by: UUID
    created_at: datetime
    state: State


@dataclass(frozen=True, slots=True)
class ReadyAdjustment:
    rule: Adjustment
    when: Condition


@dataclass(frozen=True, slots=True)
class ReadySet:
    rule: RuleSet
    entry: Condition
    exit: Condition
    adjustments: tuple[ReadyAdjustment, ...]
    sizing: Method


@dataclass(frozen=True, slots=True)
class Ready:
    """A document that was checked, with a value for every parameter."""

    document: Document
    instrument_ids: tuple[UUID, ...]
    values: Values
    sets: tuple[ReadySet, ...]
    universal_exit: Condition | None

    @property
    def timeframe(self) -> Timeframe:
        return self.document.timeframe


@dataclass(frozen=True, slots=True)
class Run:
    """One version on one account. Backtests, paper and live never share their past."""

    version_id: UUID
    account_id: UUID
    mode: Mode


class Stage(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    """No new positions. The exits of the strategy go on."""
    CLOSING = "closing"
    """Everything is sold or bought back. Then it stops."""
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Deployment:
    """One version that trades on one account."""

    id: UUID
    version_id: UUID
    account_id: UUID
    mode: Mode
    capital: Decimal
    """What the strategy may count with. Its result is a part of this amount."""
    values: Mapping[str, object]
    """For its parameters. What is missing has the value from the document."""
    stage: Stage
    reason: str
    created_by: UUID
    created_at: datetime
    changed_at: datetime

    @property
    def run(self) -> Run:
        return Run(self.version_id, self.account_id, self.mode)


class Emergency(IntEnum):
    NONE = 0
    PAUSED = 1
    CANCELLED = 2
    FLATTEN = 3
    LOCKED = 4


@dataclass(frozen=True, slots=True)
class Holding:
    """One position of this strategy, from its entry to its exit."""

    entry_id: UUID
    set_id: str
    instrument_id: UUID
    """The share or future of the universe, also when options on it are held."""
    opened_at: datetime
    result: Decimal | None
    """Profit as a part of the entry cost; below zero is a loss. None if a price is missing."""
    expiry: date | None = None
    busy: bool = False
    """An order for it is still working."""


@dataclass(frozen=True, slots=True)
class Moment:
    """What the engine knows of its own positions now."""

    as_of: datetime
    holdings: tuple[Holding, ...] = ()
    entering: frozenset[tuple[str, UUID]] = frozenset()
    """Sets and instruments whose entry order is still working."""
    result: Decimal | None = Decimal(0)
    """Of the whole strategy, as a part of its capital. None if it is not known."""
    emergency: Emergency = Emergency.NONE
    without_price: frozenset[UUID] = frozenset()
    """Nothing can be ordered here now. A step for it would be used up for nothing."""
    leave: str = ""
    """Why every position has to be closed now. Empty means that the rules decide."""


class StepKind(StrEnum):
    UNIVERSAL_EXIT = "universal_exit"
    EXIT = "exit"
    ADJUSTMENT = "adjustment"
    ENTRY = "entry"


@dataclass(frozen=True, slots=True)
class OptionQuote:
    instrument_id: UUID
    right: str
    expiry: date
    strike: Decimal
    bid: Decimal | None
    ask: Decimal | None
    delta: Decimal | None


@dataclass(frozen=True, slots=True)
class ChosenContract:
    """Which contract the rule chose, and the prices it saw."""

    instrument_id: UUID
    side: Side
    ratio: int
    bid: Decimal
    ask: Decimal
    delta: Decimal


@dataclass(frozen=True, slots=True)
class Step:
    kind: StepKind
    set_id: str
    instrument_id: UUID
    entry_id: UUID | None
    """The entry that opened the position. None for a new entry."""
    adjustment_id: str = ""
    reason: str = ""
    checks: tuple[Checked, ...] = ()
    bar_time: datetime | None = None
    number: int = 1
    """1 for the first time. An adjustment that acts once is always number 1."""

    @property
    def key(self) -> str:
        """The same step always has the same key, and a key is saved only once."""
        if self.kind is StepKind.ENTRY:
            bar = self.bar_time.astimezone(UTC).isoformat() if self.bar_time else "none"
            return f"entry/{self.set_id}/{self.instrument_id}/{bar}"
        if self.kind is StepKind.ADJUSTMENT:
            return f"adjustment/{self.entry_id}/{self.adjustment_id}/{self.number}"
        return f"exit/{self.entry_id}/{self.number}"


@dataclass(frozen=True, slots=True)
class Action:
    """A step that was saved, so it can never happen twice. Its ID is also the ID of the order intent."""

    id: UUID
    step: Step
    at: datetime
    contracts: tuple[ChosenContract, ...] = ()


@dataclass(frozen=True, slots=True)
class Fired:
    count: int
    last_at: datetime


@dataclass(frozen=True, slots=True)
class Past:
    """What this run did before. It is read from the database, so a restart changes nothing."""

    entries_today: int = 0
    entry_bars: frozenset[tuple[str, UUID, datetime | None]] = frozenset()
    adjustments: Mapping[tuple[UUID, str], Fired] = field(default_factory=dict)
    exits: Mapping[UUID, int] = field(default_factory=dict)
    """How often an exit was tried for each position. An order may fail, so it can be tried again."""


@dataclass(frozen=True, slots=True)
class Outcome:
    steps: tuple[Step, ...]
    notes: tuple[str, ...]
    """Why something could not be decided or was stopped."""
