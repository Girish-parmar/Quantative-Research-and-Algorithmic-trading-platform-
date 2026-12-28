"""What other modules may use."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.instruments.chains import OptionChain
from quantdesk.instruments.models import Instrument, Source


class InstrumentReader(Protocol):
    async def get(self, instrument_id: UUID, as_of: datetime) -> Instrument: ...
    async def get_many(self, instrument_ids: Sequence[UUID], as_of: datetime) -> dict[UUID, Instrument]: ...
    async def chain(
        self, underlying_id: UUID, as_of: datetime, *, include_adjusted: bool = False
    ) -> OptionChain: ...
    async def to_symbol(self, instrument_id: UUID, source: Source, as_of: datetime) -> str: ...
    async def from_symbol(self, source: Source, symbol: str, as_of: datetime) -> Instrument: ...
