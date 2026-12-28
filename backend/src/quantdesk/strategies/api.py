"""Routes for strategies. None of them can place an order or turn on live trading."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from quantdesk.core.domain import Mode, Permission, Principal, requires
from quantdesk.strategies.evaluator import OF_POSITION, OF_STRATEGY
from quantdesk.strategies.lifecycle import State, StateChange
from quantdesk.strategies.models import Deployment, Stage, Version
from quantdesk.strategies.python_api import PythonStrategy
from quantdesk.strategies.service import StrategyService


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PythonBody(_Body):
    code_name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
    text: Annotated[str, StringConstraints(min_length=1, max_length=50_000)]
    warmup_bars: int = Field(ge=1, le=5_000)
    document: dict[str, Any]


class StateBody(_Body):
    state: State
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    evidence_id: UUID | None = None


class DeployBody(_Body):
    version_id: UUID
    account_id: UUID
    capital: Annotated[Decimal, Field(gt=0, le=1_000_000_000, allow_inf_nan=False)]
    values: dict[str, bool | int | float | str] = Field(default={}, max_length=50)


class StageBody(_Body):
    stage: Literal["running", "paused", "closing"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class DeploymentView(BaseModel):
    id: UUID
    version_id: UUID
    account_id: UUID
    mode: Mode
    capital: Decimal
    values: dict[str, Any]
    stage: Stage
    reason: str
    created_by: UUID
    created_at: datetime
    changed_at: datetime


class VersionView(BaseModel):
    id: UUID
    strategy_id: UUID
    name: str
    number: int
    state: State
    document: dict[str, Any]
    content_hash: str
    created_by: UUID
    created_at: datetime


class StateView(BaseModel):
    number: int
    state: State
    changed_by: UUID
    changed_at: datetime
    reason: str
    evidence_id: UUID | None


class CheckView(BaseModel):
    ok: bool = True


class MeasuresView(BaseModel):
    """What conditions can measure, apart from prices and indicators."""

    general: list[str]
    position: list[str]
    """Only for an open position: exits and adjustments."""
    strategy: list[str]


def _view(item: Version) -> VersionView:
    return VersionView(
        id=item.id,
        strategy_id=item.strategy_id,
        name=item.document.name,
        number=item.number,
        state=item.state,
        document=item.document.model_dump(mode="json", exclude_none=True),
        content_hash=item.content_hash,
        created_by=item.created_by,
        created_at=item.created_at,
    )


def _state(item: StateChange) -> StateView:
    return StateView(
        number=item.number,
        state=item.state,
        changed_by=item.changed_by,
        changed_at=item.changed_at,
        reason=item.reason,
        evidence_id=item.evidence_id,
    )


def _deployment(item: Deployment) -> DeploymentView:
    return DeploymentView(
        id=item.id,
        version_id=item.version_id,
        account_id=item.account_id,
        mode=item.mode,
        capital=item.capital,
        values=dict(item.values),
        stage=item.stage,
        reason=item.reason,
        created_by=item.created_by,
        created_at=item.created_at,
        changed_at=item.changed_at,
    )


def _person(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def strategies_router(service: StrategyService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"])

    @router.post("")
    @requires(Permission.RESEARCH)
    async def save(body: dict[str, Any], request: Request) -> VersionView:
        return _view((await service.save(body, by=_person(request))).version)

    @router.post("/check")
    @requires(Permission.RESEARCH)
    async def check(body: dict[str, Any]) -> CheckView:
        await service.check(body)
        return CheckView()

    @router.post("/python")
    @requires(Permission.MANAGE_SYSTEM)
    async def save_python(body: PythonBody, request: Request) -> VersionView:
        strategy = PythonStrategy(body.code_name, body.text, body.warmup_bars, body.document)
        return _view((await service.save_python(strategy, by=_person(request))).version)

    @router.get("")
    @requires(Permission.VIEW)
    async def newest() -> list[VersionView]:
        return [_view(item) for item in await service.newest()]

    @router.get("/measures")
    @requires(Permission.VIEW)
    async def measures() -> MeasuresView:
        own = OF_POSITION | OF_STRATEGY
        return MeasuresView(
            general=sorted(service.compiler.measure_names - own),
            position=sorted(OF_POSITION),
            strategy=sorted(OF_STRATEGY),
        )

    @router.get("/versions/{version_id}")
    @requires(Permission.VIEW)
    async def read_version(version_id: UUID) -> VersionView:
        return _view(await service.get(version_id))

    @router.get("/{strategy_id}/versions")
    @requires(Permission.VIEW)
    async def versions(strategy_id: UUID) -> list[VersionView]:
        return [_view(item) for item in await service.versions_of(strategy_id)]

    @router.get("/versions/{version_id}/states")
    @requires(Permission.VIEW)
    async def states(version_id: UUID) -> list[StateView]:
        return [_state(item) for item in await service.states(version_id)]

    @router.post("/versions/{version_id}/states")
    @requires(Permission.TRADE)
    async def move(version_id: UUID, body: StateBody, request: Request) -> StateView:
        change = await service.move(
            version_id, body.state, by=_person(request), reason=body.reason, evidence_id=body.evidence_id
        )
        return _state(change)

    @router.post("/deployments")
    @requires(Permission.TRADE)
    async def deploy(
        body: DeployBody,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)],
    ) -> DeploymentView:
        person = _person(request)
        item = await service.deploy(
            body.version_id, body.account_id, body.capital, body.values, by=person, key=f"{person}/{key}"
        )
        return _deployment(item)

    @router.get("/deployments")
    @requires(Permission.VIEW)
    async def deployments(account_id: UUID) -> list[DeploymentView]:
        return [_deployment(item) for item in await service.deployments(account_id)]

    @router.post("/deployments/{deployment_id}/stage")
    @requires(Permission.TRADE)
    async def set_stage(deployment_id: UUID, body: StageBody) -> DeploymentView:
        return _deployment(await service.set_stage(deployment_id, Stage(body.stage), body.reason))

    return router
