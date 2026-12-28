"""What this module needs from others, and what they may use."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Bar
from quantdesk.performance.models import Report
from quantdesk.portfolio.models import Account, SavedValue
from quantdesk.portfolio.ports import PortfolioReader


class PriceHistory(Protocol):
    async def bars(self, instrument_id: UUID, start: datetime, end: datetime) -> Sequence[Bar]:
        """Raw prices, as they were. Empty if nothing is saved."""


class Accounts(PortfolioReader, Protocol):
    async def accounts(self) -> Sequence[Account]: ...
    async def save_value(self, account_id: UUID, at: datetime | None = None) -> SavedValue: ...


class PerformanceReader(Protocol):
    async def report(
        self, account_id: UUID, *, risk_free: float = 0.0, strategy_version_id: UUID | None = None
    ) -> Report: ...
