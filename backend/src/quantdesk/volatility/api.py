"""Routes for option quotes and volatility."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, requires
from quantdesk.history.models import Adjustment
from quantdesk.volatility.models import Detail, Measure, OptionQuote, Quality, QuoteDay
from quantdesk.volatility.service import VolatilityService

Exact = Annotated[str, StringConstraints(pattern=r"^\d{1,9}(\.\d{1,9})?$")]
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

Days = Annotated[int, Query(ge=1, le=1000)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteBody(_Body):
    option_id: UUID
    bid: Exact | None
    ask: Exact | None


class QuotesBody(_Body):
    underlying_id: UUID
    quoted_at: AwareDatetime
    available_at: AwareDatetime
    underlying_price: Exact
    rate: FiniteFloat
    dividend_yield: FiniteFloat
    source: Words
    quotes: list[QuoteBody] = Field(max_length=8000)


class SavedView(BaseModel):
    day: date
    implied_volatility: float | None
    problem: str
    contracts: int
    without_value: int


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


class PlaceView(BaseModel):
    percentile: float
    rank: float
    lowest: float
    median: float
    highest: float
    count: int


class ReportView(BaseModel):
    underlying_id: UUID
    research_only: bool = True
    implied: MeasureView
    change: MeasureView
    historical: MeasureView
    forecast: MeasureView
    risk_premium: MeasureView
    place: PlaceView | None
    forecast_errors: dict[str, float]
    """Average loss of each forecast on past periods it had not seen. Lower is better."""
    forecast_tests: int


class DayView(BaseModel):
    """One trading day. Nothing means that there was no usable price of an option."""

    day: date
    value: float | None
    source: str | None
    available_at: datetime | None


def measure_view(item: Measure) -> MeasureView:
    fields = {name: getattr(item, name) for name in MeasureView.model_fields if name != "details"}
    return MeasureView(**fields, details=dict(item.details))


def volatility_router(service: VolatilityService, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/analytics/volatility", tags=["analytics"])

    @router.post("/quotes")
    @requires(Permission.RESEARCH)
    async def record(body: QuotesBody) -> SavedView:
        quotes = tuple(OptionQuote(q.option_id, _exact(q.bid), _exact(q.ask)) for q in body.quotes)
        plain = body.model_dump(exclude={"quotes", "underlying_price"})
        saved = await service.record(
            QuoteDay(**plain, underlying_price=Decimal(body.underlying_price), quotes=quotes)
        )
        without = sum(contract.implied_volatility is None for contract in saved.contracts)
        return SavedView(
            day=saved.day,
            implied_volatility=saved.implied_volatility,
            problem=saved.problem,
            contracts=len(saved.contracts),
            without_value=without,
        )

    @router.get("/{instrument_id}/history")
    @requires(Permission.VIEW)
    async def history(instrument_id: UUID, days: Days = 365) -> list[DayView]:
        """Implied volatility for 30 days, on every finished trading day."""
        found = await service.history(instrument_id, days=days, as_of=clock.now())
        return [
            DayView(day=day, value=None, source=None, available_at=None)
            if level is None
            else DayView(day=day, value=level.value, source=level.source, available_at=level.available_at)
            for day, level in found
        ]

    @router.get("/{instrument_id}")
    @requires(Permission.VIEW)
    async def report(
        instrument_id: UUID,
        source: str,
        adjustment: Adjustment = Adjustment.RAW,
        as_of: AwareDatetime | None = None,
    ) -> ReportView:
        found = await service.report(instrument_id, source, adjustment, as_of=as_of or clock.now())
        return ReportView(
            underlying_id=found.underlying_id,
            implied=measure_view(found.implied),
            change=measure_view(found.change),
            historical=measure_view(found.historical),
            forecast=measure_view(found.forecast),
            risk_premium=measure_view(found.risk_premium),
            place=PlaceView.model_validate(found.place, from_attributes=True) if found.place else None,
            forecast_errors=found.rivals.errors,
            forecast_tests=found.rivals.periods,
        )

    return router


def _exact(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)
