"""Routes for open interest and what it shows."""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, requires
from quantdesk.history.models import Adjustment
from quantdesk.options_analytics.models import ContractDay, OpenInterestDay
from quantdesk.options_analytics.service import OptionsAnalyticsService
from quantdesk.volatility.models import Detail, Measure, Quality

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_LARGEST = 10**12


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContractBody(_Body):
    option_id: UUID
    open_interest: StrictInt | None = Field(le=_LARGEST)
    volume: StrictInt | None = Field(le=_LARGEST)


class OpenInterestBody(_Body):
    underlying_id: UUID
    day: date
    available_at: AwareDatetime
    source: Words
    contracts: list[ContractBody] = Field(max_length=8000)


class SavedView(BaseModel):
    day: date
    contracts: int
    usable_from: datetime


class MeasureView(BaseModel):
    name: str
    value: float | None
    signal: float | None
    as_of: datetime
    available_at: datetime | None
    data_day: date | None
    source: str
    delayed: bool
    sample_size: int
    quality: Quality
    reason: str
    details: dict[str, Detail]


class OptionsView(BaseModel):
    underlying_id: UUID
    research_only: bool = True
    calls: MeasureView
    puts: MeasureView
    ratio_interest: MeasureView
    ratio_volume: MeasureView
    ratio_modified: MeasureView
    trigger: MeasureView
    combined: MeasureView
    overlap: dict[str, float | None]
    """How closely the ratios move together. They share open interest, so they are not separate proof."""


def _view(item: Measure) -> MeasureView:
    fields = {name: getattr(item, name) for name in MeasureView.model_fields if name != "details"}
    return MeasureView(**fields, details=dict(item.details))


def options_router(service: OptionsAnalyticsService, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/analytics/options", tags=["analytics"])

    @router.post("/open-interest")
    @requires(Permission.RESEARCH)
    async def record(body: OpenInterestBody) -> SavedView:
        contracts = tuple(ContractDay(c.option_id, c.open_interest, c.volume) for c in body.contracts)
        item = OpenInterestDay(body.underlying_id, body.day, body.available_at, body.source, contracts)
        saved = await service.record(item)
        return SavedView(day=saved.day, contracts=len(contracts), usable_from=saved.available_at)

    @router.get("/{instrument_id}")
    @requires(Permission.VIEW)
    async def report(
        instrument_id: UUID,
        source: str,
        adjustment: Adjustment = Adjustment.RAW,
        as_of: AwareDatetime | None = None,
    ) -> OptionsView:
        found = await service.report(instrument_id, source, adjustment, as_of=as_of or clock.now())
        return OptionsView(
            underlying_id=found.underlying_id,
            calls=_view(found.calls),
            puts=_view(found.puts),
            ratio_interest=_view(found.ratio_interest),
            ratio_volume=_view(found.ratio_volume),
            ratio_modified=_view(found.ratio_modified),
            trigger=_view(found.trigger),
            combined=_view(found.combined),
            overlap=dict(found.overlap),
        )

    return router
