"""What validation needs from others."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.backtest.models import Result, Setup
from quantdesk.backtest.ports import Take, Tell
from quantdesk.validation.models import FinalPeriod, Subject, Trial


class Subjects(Protocol):
    async def strategy_of(self, version_id: UUID) -> UUID: ...
    async def written(self, version_id: UUID, values: Mapping[str, object]) -> str:
        """The values of all parameters, always written in the same way. They may still break a rule."""

    async def about(self, version_id: UUID, values: Mapping[str, object]) -> Subject: ...


class Tester(Protocol):
    """The backtester."""

    async def trial(self, setup: Setup, source_id: UUID, tell: Tell) -> Result: ...
    async def test(self, setup: Setup, tell: Tell, *, take: Take | None = None) -> Result: ...


class TrialStore(Protocol):
    async def add(self, item: Trial) -> UUID:
        """The ID of the attempt that is saved, which can be an earlier one that was the same."""

    async def end(self, item: Trial) -> None:
        """A finished attempt never changes again."""

    async def get(self, trial_id: UUID) -> Trial | None: ...
    async def count(self, strategy_id: UUID) -> int: ...
    async def of(self, strategy_id: UUID) -> Sequence[Trial]:
        """All of them, the oldest first."""


class FinalStore(Protocol):
    async def open(self, item: FinalPeriod) -> FinalPeriod:
        """Saves these days, unless the strategy already has some. Gives those that count."""

    async def get(self, strategy_id: UUID) -> FinalPeriod | None: ...
    async def use(
        self, strategy_id: UUID, used_by: UUID, rules: str, symbols: Sequence[UUID], now: datetime
    ) -> bool:
        """False if it, or a copy of it, was already used by another final test."""

    async def used_for(self, symbols: Sequence[UUID], period: FinalPeriod) -> int:
        """How many other strategies had a final test on one of these symbols that touches these days."""
