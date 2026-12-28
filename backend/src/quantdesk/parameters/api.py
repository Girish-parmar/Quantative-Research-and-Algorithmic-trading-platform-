"""Parameter routes. Decimal numbers travel as text, so they stay exact."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, StringConstraints

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.parameters.expressions import MAX_LENGTH, Formula
from quantdesk.parameters.models import Definition, ParameterSet, ParameterType, Space
from quantdesk.parameters.service import ParameterService

Plain = StrictBool | StrictInt | StrictStr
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


class SetBody(_Body):
    strategy_version_id: UUID
    name: Name
    definitions: list[DefinitionBody] = Field(max_length=50)
    values: dict[str, Plain]


class FormulaBody(_Body):
    text: Annotated[str, StringConstraints(max_length=MAX_LENGTH)]
    names: list[str] = Field(max_length=100)


class SetView(BaseModel):
    id: UUID
    strategy_version_id: UUID
    name: str
    version: int
    values: dict[str, bool | int | str]
    created_by: UUID
    created_at: datetime


class FormulaView(BaseModel):
    is_condition: bool
    names: list[str]


def _space(definitions: list[DefinitionBody]) -> Space:
    return Space(tuple(Definition(**body.model_dump()) for body in definitions))


def _view(item: ParameterSet) -> SetView:
    values = {name: v if isinstance(v, bool | int) else str(v) for name, v in item.values.items()}
    return SetView(
        id=item.id,
        strategy_version_id=item.strategy_version_id,
        name=item.name,
        version=item.version,
        values=values,
        created_by=item.created_by,
        created_at=item.created_at,
    )


def parameters_router(service: ParameterService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/parameters", tags=["parameters"])

    @router.post("/sets")
    @requires(Permission.RESEARCH)
    async def save(body: SetBody, request: Request) -> SetView:
        user_id = cast(Principal, request.state.principal).user_id
        space = _space(body.definitions)
        return _view(await service.save(body.strategy_version_id, body.name, space, body.values, by=user_id))

    @router.get("/sets")
    @requires(Permission.VIEW)
    async def versions(strategy_version_id: UUID, name: Name | None = None) -> list[SetView]:
        """All versions of one set. Without a name: the newest version of each set."""
        if name is None:
            return [_view(item) for item in await service.newest(strategy_version_id)]
        return [_view(item) for item in await service.versions(strategy_version_id, name)]

    @router.get("/sets/{set_id}")
    @requires(Permission.VIEW)
    async def read(set_id: UUID) -> SetView:
        return _view(await service.get(set_id))

    @router.post("/formula/check")
    @requires(Permission.RESEARCH)
    async def check(body: FormulaBody) -> FormulaView:
        formula = Formula(body.text, body.names)
        return FormulaView(is_condition=formula.is_condition, names=sorted(formula.names))

    return router
