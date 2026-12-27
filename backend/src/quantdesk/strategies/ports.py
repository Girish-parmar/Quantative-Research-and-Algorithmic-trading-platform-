"""What strategies need from others, and what other modules may use."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Action, ChosenContract, OptionQuote, Past, Run, Step, Version


class EventDates(Protocol):
    async def next(
        self, instrument_id: UUID, kind: str, as_of: datetime
    ) -> datetime | Literal["none", "unknown"]: ...


class OptionQuotes(Protocol):
    async def quotes(self, underlying_id: UUID, as_of: datetime) -> Sequence[OptionQuote]: ...


class Evidence(Protocol):
    """Backtests and validation answer here (T070, T071)."""

    async def shows(self, version_id: UUID, state: State, evidence_id: UUID) -> bool: ...
    async def covers(self, version_id: UUID, values: Mapping[str, object]) -> bool:
        """Whether these values passed the final test, and not only others."""


class ActionLog(Protocol):
    """Remembers every step. The database keeps it for paper; a backtest keeps it in memory."""

    async def past(self, run: Run, as_of: datetime) -> Past: ...

    async def add(
        self, run: Run, step: Step, contracts: tuple[ChosenContract, ...], at: datetime, max_entries: int
    ) -> Action | None:
        """None if this step already happened, or if there were enough entries today."""

    async def all(self, run: Run) -> list[Action]: ...


class StrategyReader(Protocol):
    async def get(self, version_id: UUID) -> Version: ...
