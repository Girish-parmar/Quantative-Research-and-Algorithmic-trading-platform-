"""What this module needs, and what other modules may use."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quantdesk.features.models import FeatureRequest, FeatureTable
from quantdesk.market_events.models import EarningsDate, MarketEvent
from quantdesk.volatility.models import Level


class LevelVersions(Protocol):
    async def versions(
        self, underlying_id: UUID, first: date, last: date, *, as_of: datetime
    ) -> list[tuple[date, Level]]: ...


class EventHistory(Protocol):
    async def between(
        self, instrument_id: UUID | None, start: datetime, end: datetime, *, as_of: datetime
    ) -> list[MarketEvent]: ...

    async def earnings_over_time(
        self, instrument_id: UUID, moments: Sequence[datetime]
    ) -> list[EarningsDate]: ...


class FeatureReader(Protocol):
    async def build(self, request: FeatureRequest, *, as_of: datetime) -> FeatureTable: ...
