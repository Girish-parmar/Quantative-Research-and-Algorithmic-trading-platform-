"""Routes to list, preview and save indicators."""

import json
from typing import Annotated, Any, cast
from uuid import UUID

import numpy as np
from fastapi import APIRouter, Request
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.indicators.custom import MAX_TEXT
from quantdesk.indicators.models import Bars, CustomKind, Draft, IndicatorInfo
from quantdesk.indicators.service import IndicatorService
from quantdesk.parameters.expressions import MAX_LENGTH
from quantdesk.parameters.models import Definition, ParameterType, Space

type Plain = StrictBool | StrictInt | StrictStr
Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DefinitionBody(_Body):
    name: Name
    type: ParameterType
    default: Plain
    min: StrictInt | StrictStr | None = None
    max: StrictInt | StrictStr | None = None
    step: StrictInt | StrictStr | None = None
    choices: tuple[str, ...] = ()


class FormulaBody(_Body):
    name: Name
    text: Annotated[str, StringConstraints(max_length=MAX_LENGTH)]
    definitions: list[DefinitionBody] = Field(default=[], max_length=20)


class PythonBody(_Body):
    name: Name
    text: Annotated[str, StringConstraints(max_length=MAX_TEXT)]
    definitions: list[DefinitionBody] = Field(default=[], max_length=20)
    outputs: tuple[Name, ...] = ("value",)
    warmup_bars: int = 1


class BarBody(_Body):
    start: AwareDatetime
    open: FiniteFloat
    high: FiniteFloat
    low: FiniteFloat
    close: FiniteFloat
    volume: FiniteFloat


class PreviewBody(_Body):
    name: Name
    version: Name | None = None
    parameters: dict[str, Plain] = {}
    bars: list[BarBody] = Field(max_length=5000)


class IndicatorView(BaseModel):
    name: str
    version: str
    title: str
    outputs: tuple[str, ...]
    warmup_bars: int
    custom: bool
    definitions: list[dict[str, Any]]


class PreviewView(BaseModel):
    name: str
    version: str
    values: dict[str, list[float | None]]
    """One number for each bar. Nothing means that there is no value yet."""


def _view(item: IndicatorInfo) -> IndicatorView:
    names = ("name", "version", "title", "outputs", "warmup_bars", "custom")
    return IndicatorView(
        **{name: getattr(item, name) for name in names}, definitions=json.loads(item.space.to_json())
    )


def _space(definitions: list[DefinitionBody]) -> Space:
    return Space(tuple(Definition(**body.model_dump()) for body in definitions))


def _bars(bodies: list[BarBody]) -> Bars:
    rows = [(b.start.timestamp(), b.open, b.high, b.low, b.close, b.volume) for b in bodies]
    return Bars(*np.array(rows, dtype=np.float64).reshape(-1, 6).T)


def _user(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def indicators_router(service: IndicatorService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/indicators", tags=["indicators"])

    @router.get("")
    @requires(Permission.VIEW)
    async def read() -> list[IndicatorView]:
        return [_view(item) for item in await service.all()]

    @router.post("/preview")
    @requires(Permission.RESEARCH)
    async def preview(body: PreviewBody) -> PreviewView:
        item = await service.info(body.name, body.version)
        found = await service.compute(body.name, body.parameters, _bars(body.bars), version=item.version)
        values = {
            name: [None if np.isnan(value) else float(value) for value in column]
            for name, column in found.items()
        }
        return PreviewView(name=item.name, version=item.version, values=values)

    @router.post("/formulas")
    @requires(Permission.RESEARCH)
    async def save_formula(body: FormulaBody, request: Request) -> IndicatorView:
        space = _space(body.definitions)
        draft = Draft(body.name, CustomKind.FORMULA, body.text, space, ("value",), 1)
        return _view(await service.save(draft, by=_user(request)))

    @router.post("/python")
    @requires(Permission.MANAGE_SYSTEM)  # only the owner, because a closed process is not a full barrier
    async def save_python(body: PythonBody, request: Request) -> IndicatorView:
        space = _space(body.definitions)
        draft = Draft(body.name, CustomKind.PYTHON, body.text, space, body.outputs, body.warmup_bars)
        return _view(await service.save(draft, by=_user(request)))

    return router
