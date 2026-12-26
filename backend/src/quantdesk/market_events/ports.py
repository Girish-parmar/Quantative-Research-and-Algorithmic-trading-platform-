"""What other modules may use."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.market_events.models import EarningsDate, MarketEvent


class EventReader(Protocol):
    async def between(
        self, instrument_id: UUID | None, start: datetime, end: datetime, *, as_of: datetime
    ) -> list[MarketEvent]: ...
    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]: ...
    async def next_earnings(self, instrument_id: UUID, *, as_of: datetime) -> EarningsDate: ...
