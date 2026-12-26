"""Routes for live prices. A price is always shown with its status."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, Timeframe, requires
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.livedata.models import PriceStatus
from quantdesk.livedata.service import LiveDataService


class PriceView(BaseModel):
    instrument_id: UUID
    status: PriceStatus
    bid: Decimal | None = None
    ask: Decimal | None = None
    last: Decimal | None = None
    priced_at: datetime | None = None


class LiveBarView(BaseModel):
    start: datetime
    end: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def live_router(service: LiveDataService, instruments: InstrumentReader, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/live", tags=["live prices"])

    @router.get("")
    @requires(Permission.VIEW)
    async def prices() -> list[PriceView]:
        names = ("bid", "ask", "last", "priced_at")
        return [
            PriceView(
                instrument_id=item.instrument_id,
                status=item.status,
                **{name: getattr(item.price, name) for name in names if item.price},
            )
            for item in await service.prices()
        ]

    @router.put("/{instrument_id}")
    @requires(Permission.TRADE)
    async def watch(instrument_id: UUID) -> None:
        await instruments.get(instrument_id, clock.now())  # it must exist
        await service.watch(instrument_id)

    @router.delete("/{instrument_id}")
    @requires(Permission.TRADE)
    async def unwatch(instrument_id: UUID) -> None:
        await service.unwatch(instrument_id)

    @router.get("/{instrument_id}/bars")
    @requires(Permission.VIEW)
    async def bars(
        instrument_id: UUID, timeframe: Timeframe, start: AwareDatetime, end: AwareDatetime
    ) -> list[LiveBarView]:
        found = await service.bars(instrument_id, timeframe, start, end, as_of=clock.now())
        return [
            LiveBarView(**{name: getattr(bar, name) for name in LiveBarView.model_fields}) for bar in found
        ]

    return router
