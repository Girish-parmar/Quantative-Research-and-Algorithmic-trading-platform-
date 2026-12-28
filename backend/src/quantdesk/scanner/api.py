"""Routes for scans."""

from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from quantdesk.core.domain import Permission, Principal, Timeframe, requires
from quantdesk.parameters.api import DefinitionBody, Plain
from quantdesk.parameters.models import Definition, Space
from quantdesk.scanner.conditions import Answer, operand_to_json, parse, parse_operand, to_json
from quantdesk.scanner.models import MAX_INSTRUMENTS, Scan, ScanDraft, ScanResult
from quantdesk.scanner.service import ScannerService

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class ScanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Words
    condition: dict[str, Any]
    rank_by: dict[str, Any] | None = None
    highest_first: bool = True
    instrument_ids: list[UUID] = Field(min_length=1, max_length=MAX_INSTRUMENTS)
    timeframe: Timeframe = Timeframe.D1
    source: Words
    prices: Literal["raw", "split", "all"] = "raw"
    definitions: list[DefinitionBody] = Field(default=[], max_length=50)
    values: dict[str, Plain] = {}


class ScanView(BaseModel):
    id: UUID
    name: str
    version: int
    condition: dict[str, Any]
    rank_by: Any
    highest_first: bool
    instrument_ids: list[UUID]
    timeframe: Timeframe
    source: str
    prices: str
    values: dict[str, bool | int | str]
    created_at: datetime


class CheckedView(BaseModel):
    text: str
    left: float | None
    right: float | None
    met: bool | None


class AnswerView(BaseModel):
    instrument_id: UUID
    met: bool | None
    """None means unknown. The reason says why."""
    rank_value: float | None
    checks: list[CheckedView]
    reason: str
    delayed: bool
    bar_time: datetime | None


class ResultView(BaseModel):
    scan_id: UUID
    as_of: datetime
    research_only: bool = True
    matches: list[AnswerView]
    others: list[AnswerView]
    unfinished: list[UUID]
    seconds: float


def _view(scan: Scan) -> ScanView:
    draft = scan.draft
    return ScanView(
        id=scan.id,
        name=draft.name,
        version=scan.version,
        condition=to_json(draft.condition),
        rank_by=None if draft.rank_by is None else operand_to_json(draft.rank_by),
        highest_first=draft.highest_first,
        instrument_ids=list(draft.instrument_ids),
        timeframe=draft.timeframe,
        source=draft.source,
        prices=draft.prices,
        values={name: v if isinstance(v, bool | int) else str(v) for name, v in draft.values.items()},
        created_at=scan.created_at,
    )


def _answer(item: Answer) -> AnswerView:
    checks = [CheckedView(text=c.text, left=c.left, right=c.right, met=c.met) for c in item.checks]
    return AnswerView(
        instrument_id=item.instrument_id,
        met=item.met,
        rank_value=item.rank_value,
        checks=checks,
        reason=item.reason,
        delayed=item.delayed,
        bar_time=item.bar_time,
    )


def _result(found: ScanResult) -> ResultView:
    return ResultView(
        scan_id=found.scan_id,
        as_of=found.as_of,
        matches=[_answer(item) for item in found.matches],
        others=[_answer(item) for item in found.others],
        unfinished=list(found.unfinished),
        seconds=found.seconds,
    )


def scanner_router(service: ScannerService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/scans", tags=["scans"])

    @router.post("")
    @requires(Permission.RESEARCH)
    async def save(body: ScanBody, request: Request) -> ScanView:
        draft = ScanDraft(
            name=body.name,
            condition=parse(body.condition),
            rank_by=None if body.rank_by is None else parse_operand(body.rank_by),
            highest_first=body.highest_first,
            instrument_ids=tuple(body.instrument_ids),
            timeframe=body.timeframe,
            source=body.source,
            prices=body.prices,
            space=Space(tuple(Definition(**item.model_dump()) for item in body.definitions)),
            values=body.values,
        )
        return _view(await service.save(draft, by=cast(Principal, request.state.principal).user_id))

    @router.get("")
    @requires(Permission.VIEW)
    async def newest() -> list[ScanView]:
        return [_view(item) for item in await service.all()]

    @router.get("/{scan_id}")
    @requires(Permission.VIEW)
    async def read(scan_id: UUID) -> ScanView:
        return _view(await service.get(scan_id))

    @router.post("/{scan_id}/run")
    @requires(Permission.RESEARCH)
    async def run(scan_id: UUID, as_of: AwareDatetime | None = None) -> ResultView:
        return _result(await service.run(scan_id, as_of=as_of))

    return router
