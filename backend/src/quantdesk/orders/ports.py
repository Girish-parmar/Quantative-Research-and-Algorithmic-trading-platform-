"""What orders need from others, and what other modules may use."""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Fill, OrderIntent
from quantdesk.orders.models import Check, Message, OrderEvent, SavedOrder
from quantdesk.portfolio.models import AccountValue, Details, Saved, SavedValue
from quantdesk.risk.models import Facts

type Edit = Callable[[SavedOrder, tuple[Decimal, ...]], SavedOrder]
"""Gets the order and what its saved fills add up to."""


class OrderStore(Protocol):
    """Each method is all or nothing. The database keeps it for paper; a backtest keeps it in memory."""

    async def add(self, order: SavedOrder) -> SavedOrder:
        """If the order exists already, that one is given back and nothing is saved."""

    async def get(self, client_order_id: str) -> SavedOrder | None: ...

    async def change(self, client_order_id: str, edit: Edit, message: Message | None = None) -> SavedOrder:
        """Only one change at a time for an order. A message that was handled before changes nothing."""

    async def open(self, account_id: UUID) -> list[SavedOrder]: ...
    async def newest(self, account_id: UUID, limit: int) -> list[SavedOrder]: ...
    async def of_strategy(self, account_id: UUID, version_id: UUID, limit: int) -> list[SavedOrder]:
        """The newest ones, the oldest of them first."""

    async def fills(self, client_order_id: str) -> list[Fill]: ...
    async def story(self, client_order_id: str) -> list[OrderEvent]: ...
    async def sent_since(self, account_id: UUID, since: datetime) -> int: ...
    async def entries_since(
        self, account_id: UUID, strategy_version_id: UUID, since: datetime, besides: UUID | None = None
    ) -> int:
        """Entries, not orders: one entry may need several. `besides` is an entry that does not count."""

    async def of_entry(self, account_id: UUID, entry_id: UUID) -> list[SavedOrder]:
        """Every order that belongs to one position, the oldest first."""

    async def unsettled(self, account_id: UUID, since: datetime) -> frozenset[str]:
        """Orders that traded more than the ledger knows, among those that changed since then."""

    async def not_in_ledger(self, account_id: UUID) -> list[tuple[SavedOrder, Fill]]: ...
    async def in_ledger(self, account_id: UUID, fill: Fill) -> None: ...

    async def save_check(self, check: Check) -> None: ...
    async def last_check(self, account_id: UUID, *, clean: bool = False) -> Check | None: ...


class MarketFacts(Protocol):
    async def facts(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Facts]:
        """Also of what lies under an option. Something that is not known is left out."""

    async def fees_per_unit(self, intent: OrderIntent, as_of: datetime) -> Decimal | None: ...


class Safety(Protocol):
    """Everything outside of the orders that forbids new entries, such as the emergency level."""

    async def blocks(self, account_id: UUID) -> tuple[str, ...]: ...

    async def stops(self, account_id: UUID) -> str:
        """Why not even an exit may be sent. Empty means that it may."""


class Books(Protocol):
    """The portfolio."""

    async def value(self, account_id: UUID) -> AccountValue: ...
    async def values(self, account_id: UUID) -> Sequence[SavedValue]: ...
    async def record_fill(self, account_id: UUID, fill: Fill, details: Details) -> Saved: ...

    async def record_shared_fill(self, account_id: UUID, fill: Fill, details: Details) -> None:
        """A fill that belongs to nobody in particular. It is shared among those who held it."""
