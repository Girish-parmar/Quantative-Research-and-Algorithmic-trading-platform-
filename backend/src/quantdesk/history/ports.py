"""What other modules may use."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.history.models import BarSet, Series


class HistoryReader(Protocol):
    async def bars(
        self, series: Series, start: datetime, end: datetime, *, as_of: datetime, version: UUID | None = None
    ) -> BarSet: ...
