"""Routes for past prices. Prices travel as text, so they stay exact."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, Principal, Timeframe, TradingCalendar, requires
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment, Batch, Incoming, Series
from quantdesk.history.providers.csv_file import read_csv
from quantdesk.history.service import HistoryService

FILE_SOURCE = "file"
_MOST_BARS = 10_000


class FileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument_id: UUID
    timeframe: Timeframe
    start: AwareDatetime
    end: AwareDatetime
    time_zone: str
    text: str
    adjustment: Adjustment = Adjustment.RAW
    accept_reason: Annotated[str, StringConstraints(max_length=300)] = ""


class FindingView(BaseModel):
    check: str
    severity: str
    count: int
    first_at: datetime
    detail: str


class BatchView(BaseModel):
    id: UUID
    timeframe: Timeframe
    source: str
    adjustment: Adjustment
    start: datetime
    end: datetime
    accepted: bool
    accept_reason: str
    findings: list[FindingView]
    bar_count: int
    created_at: datetime


class BarView(BaseModel):
    start: datetime
    end: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str


class BarsView(BaseModel):
    source: str
    adjustment: Adjustment
    as_of: datetime
    version: UUID
    data_hash: str
    missing: int
    bars: list[BarView]


def _view(batch: Batch) -> BatchView:
    series = batch.series
    return BatchView(
        id=batch.id,
        timeframe=series.timeframe,
        source=series.source,
        adjustment=series.adjustment,
        start=batch.start,
        end=batch.end,
        accepted=batch.accepted,
        accept_reason=batch.accept_reason,
        findings=[
            FindingView(**{name: getattr(f, name) for name in FindingView.model_fields})
            for f in batch.findings
        ],
        bar_count=batch.bar_count,
        created_at=batch.created_at,
    )


def history_router(service: HistoryService, calendar: TradingCalendar, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/data", tags=["data"])

    @router.post("/files")
    @requires(Permission.RESEARCH)
    async def add_file(body: FileBody, request: Request) -> BatchView:
        user_id = cast(Principal, request.state.principal).user_id
        bars = tuple(read_csv(body.text, body.timeframe, body.time_zone, calendar))
        series = Series(body.instrument_id, body.timeframe, FILE_SOURCE, body.adjustment)
        incoming = Incoming(series, body.start, body.end, bars, ((body.text.encode(), "csv"),))
        return _view(await service.save(incoming, by=user_id, accept_reason=body.accept_reason))

    @router.get("/batches")
    @requires(Permission.VIEW)
    async def batches(instrument_id: UUID) -> list[BatchView]:
        return [_view(batch) for batch in await service.batches(instrument_id)]

    @router.get("/bars")
    @requires(Permission.VIEW)
    async def bars(
        instrument_id: UUID,
        timeframe: Timeframe,
        start: AwareDatetime,
        end: AwareDatetime,
        source: str,
        adjustment: Adjustment = Adjustment.RAW,
        as_of: AwareDatetime | None = None,
        version: UUID | None = None,
    ) -> BarsView:
        now = clock.now()
        as_of = as_of or now
        if as_of > now:
            raise HistoryError("The future is not known yet.")
        series = Series(instrument_id, timeframe, source, adjustment)
        found = await service.bars(series, start, end, as_of=as_of, version=version)
        if len(found.bars) > _MOST_BARS:
            raise HistoryError(f"Ask for at most {_MOST_BARS} bars at once.")
        return BarsView(
            source=source,
            adjustment=adjustment,
            as_of=as_of,
            version=found.version,
            data_hash=found.data_hash,
            missing=found.missing,
            bars=[
                BarView(
                    start=bar.start,
                    end=bar.end,
                    open=_text(bar.open),
                    high=_text(bar.high),
                    low=_text(bar.low),
                    close=_text(bar.close),
                    volume=_text(bar.volume),
                )
                for bar in found.bars
            ],
        )

    return router


def _text(value: object) -> str:
    """At least two decimals and no useless zeros: 470.1 becomes 470.10."""
    whole, _, rest = f"{value:f}".partition(".")
    return f"{whole}.{rest.rstrip('0').ljust(2, '0')}"
