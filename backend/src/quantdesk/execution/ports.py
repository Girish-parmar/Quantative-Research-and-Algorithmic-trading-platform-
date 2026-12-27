"""What the engine needs. Backtest, replay and paper differ only in what stands behind these."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Fill, Mode, OrderIntent
from quantdesk.execution.models import Span, Trades
from quantdesk.orders.models import Part, SavedOrder, Seen
from quantdesk.orders.ports import MarketFacts
from quantdesk.portfolio.models import AccountValue
from quantdesk.slippage.calibration import Observation
from quantdesk.strategies.models import Action, Deployment, Emergency, Moment, Ready, Run, Stage


class Strategies(Protocol):
    async def ready(self, version_id: UUID, values: Mapping[str, object]) -> Ready: ...

    async def step(
        self, run: Run, moment: Moment, values: Mapping[str, object] | None = None
    ) -> tuple[tuple[Action, ...], tuple[str, ...]]: ...

    async def deployments(self, account_id: UUID, *, active: bool = False) -> list[Deployment]: ...
    async def set_stage(self, deployment_id: UUID, new: Stage, reason: str) -> Deployment: ...


class Steps(Protocol):
    async def all(self, run: Run) -> list[Action]: ...


class Orders(Protocol):
    async def place(
        self,
        intent: OrderIntent,
        *,
        entry_id: UUID | None = None,
        planned_loss: Decimal | None = None,
        seen: Seen | None = None,
        part: Part | None = None,
    ) -> SavedOrder: ...

    async def cancel(self, client_order_id: str) -> SavedOrder: ...
    async def cancel_entries(self, account_id: UUID) -> None: ...
    async def tick(self, account_id: UUID) -> None: ...
    async def is_check_due(self, account_id: UUID) -> bool: ...
    async def reconcile(self, account_id: UUID) -> object: ...
    async def blocked(self, account_id: UUID) -> tuple[str, ...]: ...
    async def open(self, account_id: UUID) -> list[SavedOrder]: ...
    async def of_strategy(self, account_id: UUID, version_id: UUID) -> list[SavedOrder]: ...
    async def unsettled(self, account_id: UUID) -> frozenset[str]: ...
    async def fills(self, client_order_id: str) -> list[Fill]: ...


class Market(MarketFacts, Protocol):
    async def daily_volatility(self, instrument_id: UUID, as_of: datetime) -> Decimal | None: ...

    async def usual_volume(self, instrument_id: UUID, as_of: datetime) -> Sequence[Span]:
        """Of the last days before that day, in short spans. Empty if it is not known."""


class TradeReader(Protocol):
    async def of(self, run: Run, since: datetime) -> Trades:
        """The open trades, and the results of those that closed since then."""


class Values(Protocol):
    async def value(self, account_id: UUID) -> AccountValue: ...


class Levels(Protocol):
    async def level(self, account_id: UUID) -> Emergency: ...


class FillSeen(Protocol):
    """Learns how much worse the real prices are."""

    async def record_fill(
        self, fill_id: str, instrument_id: UUID, seen: Observation, mode: Mode, filled_at: datetime
    ) -> None: ...


class Watching(Protocol):
    async def watch(self, instrument_ids: Sequence[UUID]) -> None:
        """Ask for live prices of these."""
