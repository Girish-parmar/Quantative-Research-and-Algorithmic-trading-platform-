"""Routes for open interest, seasonality and rotation."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, requires
from quantdesk.history.models import Adjustment
from quantdesk.options_analytics.models import ContractDay, OpenInterestDay
from quantdesk.options_analytics.rotation import Zone
from quantdesk.options_analytics.seasonality import Kind as SeasonKind
from quantdesk.options_analytics.seasonality import Pattern, Summary
from quantdesk.options_analytics.service import START_AMOUNT, OptionsAnalyticsService
from quantdesk.volatility.models import Detail, Measure, Quality

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_LARGEST = 10**12
Days = Annotated[int, Query(ge=1, le=1000)]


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


class SummaryView(BaseModel):
    average: float | None
    median: float | None
    win_rate: float | None
    count: int
    low: float | None
    high: float | None


class PatternView(BaseModel):
    kind: SeasonKind
    label: str
    whole: SummaryView
    first_half: SummaryView
    second_half: SummaryView
    chance: float | None
    tested_together: int
    passed: bool
    signal: float | None
    reason: str


class SeasonalityView(BaseModel):
    instrument_id: UUID
    research_only: bool = True
    next_day: date
    first_day: date | None
    today: MeasureView
    patterns: list[PatternView]


class PointView(BaseModel):
    day: date
    ratio: float
    momentum: float
    zone: Zone


class PastView(BaseModel):
    """Before costs. The past does not promise the future."""

    asset: SummaryView
    benchmark: SummaryView
    difference: SummaryView


class RotationView(BaseModel):
    instrument_id: UUID
    benchmark_id: UUID
    research_only: bool = True
    measure: MeasureView
    trail: list[PointView]
    past: PastView | None


class DayView(BaseModel):
    """One trading day. A ratio that could not be made is empty, never zero."""

    day: date
    ratio_interest: float | None
    ratio_volume: float | None
    ratio_modified: float | None
    source: str | None
    available_at: datetime | None


def _summary(item: Summary) -> SummaryView:
    return SummaryView(**{name: getattr(item, name) for name in SummaryView.model_fields})


def _pattern(item: Pattern) -> PatternView:
    parts = ("whole", "first_half", "second_half")
    plain = {name: getattr(item, name) for name in PatternView.model_fields if name not in parts}
    return PatternView(
        **plain,
        whole=_summary(item.whole),
        first_half=_summary(item.first_half),
        second_half=_summary(item.second_half),
    )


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

    @router.get("/{instrument_id}/history")
    @requires(Permission.VIEW)
    async def history(instrument_id: UUID, days: Days = 365) -> list[DayView]:
        """The put-call ratios of every finished trading day."""
        found = await service.history(instrument_id, days=days, as_of=clock.now())
        names = [name for name in DayView.model_fields if name != "day"]
        return [
            DayView(day=day, **{name: getattr(item, name, None) for name in names}) for day, item in found
        ]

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

    @router.get("/{instrument_id}/seasonality")
    @requires(Permission.VIEW)
    async def seasonality(
        instrument_id: UUID,
        source: str,
        adjustment: Adjustment = Adjustment.RAW,
        as_of: AwareDatetime | None = None,
    ) -> SeasonalityView:
        found = await service.seasonality(instrument_id, source, adjustment, as_of=as_of or clock.now())
        return SeasonalityView(
            instrument_id=found.instrument_id,
            next_day=found.next_day,
            first_day=found.first_day,
            today=_view(found.today),
            patterns=[_pattern(item) for item in found.patterns],
        )

    @router.get("/{instrument_id}/rotation")
    @requires(Permission.VIEW)
    async def rotation(
        instrument_id: UUID,
        benchmark_id: UUID,
        source: str,
        adjustment: Adjustment = Adjustment.RAW,
        amount: Decimal = START_AMOUNT,
        as_of: AwareDatetime | None = None,
    ) -> RotationView:
        found = await service.rotation(
            instrument_id, benchmark_id, source, adjustment, as_of=as_of or clock.now(), amount=amount
        )
        past = found.past
        return RotationView(
            instrument_id=found.instrument_id,
            benchmark_id=found.benchmark_id,
            measure=_view(found.measure),
            trail=[
                PointView(day=p.day, ratio=p.ratio, momentum=p.momentum, zone=p.zone) for p in found.trail
            ],
            past=None
            if past is None
            else PastView(
                asset=_summary(past.asset),
                benchmark=_summary(past.benchmark),
                difference=_summary(past.difference),
            ),
        )

    return router
