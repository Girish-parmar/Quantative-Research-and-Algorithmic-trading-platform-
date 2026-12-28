"""What this module needs, and what other modules may use."""

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quantdesk.volatility.models import DayVolatility, Level


class CompanyEvents(Protocol):
    """Known events of one instrument. Joined to the market events in the wiring."""

    async def splits(
        self, instrument_id: UUID, start: datetime, end: datetime, *, as_of: datetime
    ) -> list[date]: ...

    async def had_earnings(
        self, instrument_id: UUID, start: datetime, end: datetime, *, as_of: datetime
    ) -> bool | None:
        """None means that the earnings dates are not known."""


class VolatilityReader(Protocol):
    async def day(self, underlying_id: UUID, day: date, *, as_of: datetime) -> DayVolatility | None: ...

    async def levels(
        self, underlying_id: UUID, first: date, last: date, *, as_of: datetime
    ) -> dict[date, Level]: ...
