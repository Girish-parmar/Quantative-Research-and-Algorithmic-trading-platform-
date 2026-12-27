"""What the scanner needs from others. The wiring joins it to the stored prices and the analytics."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from quantdesk.core.domain import Timeframe
from quantdesk.volatility.models import Measure

if TYPE_CHECKING:
    from quantdesk.scanner.conditions import MeasureValue, View


class MeasureReader(Protocol):
    @property
    def names(self) -> frozenset[str]: ...

    async def read(
        self, instrument_id: UUID, wanted: "Collection[MeasureValue]", view: "View"
    ) -> "Mapping[MeasureValue, Measure]": ...


class BarReader(Protocol):
    async def recent(
        self,
        instrument_ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        prices: str,
        count: int,
        *,
        as_of: datetime,
    ) -> "list[View]":
        """The last bars of each instrument, in the same order. A problem is named in its view."""
