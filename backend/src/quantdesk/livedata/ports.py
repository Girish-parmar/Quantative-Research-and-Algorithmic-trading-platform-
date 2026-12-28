"""What other modules may use, and what a source of live prices must offer."""

from collections.abc import AsyncGenerator, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.core.domain import Bar
from quantdesk.livedata.models import LivePrice, PriceEvent


class LivePriceReader(Protocol):
    async def price_for_entry(self, instrument_id: UUID) -> LivePrice:
        """Raise UnusablePriceError unless the price is fresh."""


class MinuteHistory(Protocol):
    async def minutes(self, instrument_id: UUID, start: datetime, end: datetime) -> list[Bar] | None:
        """All minute bars of this period. None if the source does not have it yet."""


class PriceSource(Protocol):
    @property
    def name(self) -> str: ...

    def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        """Send a `Beat` as soon as it is connected, and at least once a second after that.

        It ends or raises an error when the connection is lost. It never reconnects by itself,
        because then nobody would notice the gap.
        """
