"""Read instruments. They are added by the data downloads, not through the web."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, requires
from quantdesk.instruments.models import Instrument, Kind, Right, Source
from quantdesk.instruments.service import InstrumentService

Symbol = Annotated[str, Query(min_length=1, max_length=40)]


class InstrumentView(BaseModel):
    id: UUID
    kind: Kind
    symbol: str
    exchange: str
    currency: str
    multiplier: Decimal
    tick_size: Decimal
    valid_from: datetime
    valid_to: datetime | None
    underlying_id: UUID | None
    expiry: date | None
    strike: Decimal | None
    right: Right | None
    adjusted: bool


class ChainView(BaseModel):
    as_of: datetime
    contracts: list[InstrumentView]
    hidden_adjusted: int


def _view(item: Instrument) -> InstrumentView:
    return InstrumentView.model_validate(item, from_attributes=True)


def instruments_router(service: InstrumentService, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/instruments", tags=["instruments"])

    @router.get("")
    @requires(Permission.VIEW)
    async def find(
        symbol: Symbol, source: Source = Source.OWN, as_of: AwareDatetime | None = None
    ) -> InstrumentView:
        return _view(await service.from_symbol(source, symbol, as_of or clock.now()))

    @router.get("/{instrument_id}")
    @requires(Permission.VIEW)
    async def read(instrument_id: UUID, as_of: AwareDatetime | None = None) -> InstrumentView:
        return _view(await service.get(instrument_id, as_of or clock.now()))

    @router.get("/{instrument_id}/chain")
    @requires(Permission.VIEW)
    async def chain(
        instrument_id: UUID, as_of: AwareDatetime | None = None, include_adjusted: bool = False
    ) -> ChainView:
        found = await service.chain(instrument_id, as_of or clock.now(), include_adjusted=include_adjusted)
        contracts = [_view(contract) for contract in found.contracts]
        return ChainView(as_of=found.as_of, contracts=contracts, hidden_adjusted=found.hidden_adjusted)

    return router
