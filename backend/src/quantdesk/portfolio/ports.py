"""What other modules may use, and what the portfolio needs from them."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Fill
from quantdesk.portfolio.models import Account, AccountValue, Details, Holder, Lot, Mark, Saved, SavedValue


class MarkSource(Protocol):
    async def marks(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Mark]:
        """An instrument without a usable price may be missing."""


class PortfolioReader(Protocol):
    async def account(self, account_id: UUID) -> Account: ...
    async def lots(self, account_id: UUID) -> dict[Holder, Lot]: ...
    async def value(self, account_id: UUID) -> AccountValue: ...
    async def history(self, account_id: UUID, *, newest: int | None = None) -> list[Saved]: ...
    async def values(self, account_id: UUID) -> Sequence[SavedValue]: ...


class FillRecorder(Protocol):
    async def record_fill(self, account_id: UUID, fill: Fill, details: Details) -> Saved: ...
