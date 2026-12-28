"""What risk needs, and what other modules may use."""

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import OrderIntent
from quantdesk.market_events.models import MarketEvent
from quantdesk.risk.models import ApprovedOrder, Decision, RiskSnapshot, RuleResult, WorkingOrder


class RiskRule(Protocol):
    name: str

    def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult: ...


class SnapshotReader(Protocol):
    """Reads positions, orders, cash and prices. It is called while the account is locked."""

    async def read(self, intent: OrderIntent, as_of: datetime) -> RiskSnapshot: ...


class RestrictionReader(Protocol):
    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]: ...


class Turn(Protocol):
    """One decision at a time for each account."""

    async def approvals(self, now: datetime) -> list[WorkingOrder]: ...
    async def save(self, decision: Decision) -> None: ...


class DecisionBook(Protocol):
    def turn(self, account_id: UUID) -> AbstractAsyncContextManager[Turn]: ...
    async def get(self, decision_id: UUID) -> Decision | None: ...
    async def newest(self, account_id: UUID | None, limit: int) -> list[Decision]: ...


class RiskGate(Protocol):
    async def decide(
        self, intent: OrderIntent, reader: SnapshotReader
    ) -> tuple[Decision, ApprovedOrder | None]: ...
    async def confirm(self, order: ApprovedOrder) -> None: ...
