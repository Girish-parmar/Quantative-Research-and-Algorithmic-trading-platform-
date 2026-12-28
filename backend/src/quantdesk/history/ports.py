"""What other modules may use, and what a source of past prices must offer."""

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Adjustment, BarSet, Fetched, Series
from quantdesk.instruments.models import Kind, Source


class HistoryReader(Protocol):
    async def bars(
        self, series: Series, start: datetime, end: datetime, *, as_of: datetime, version: UUID | None = None
    ) -> BarSet: ...


class HistorySource(Protocol):
    """An answer without bars means that the source has none. Every other problem is an error."""

    @property
    def adjustment(self) -> Adjustment: ...
    @property
    def symbols(self) -> Source:
        """Whose names this source uses."""

    def first_day(self, kind: Kind) -> date | None:
        """The source has nothing before this day. None if it does not say."""

    def newest(self, now: datetime) -> datetime:
        """The latest moment that may be asked."""

    async def fetch(
        self, symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched: ...
