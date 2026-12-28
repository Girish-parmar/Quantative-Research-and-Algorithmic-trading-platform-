"""Routes for searches. A search runs later in the research process, so the answer is its ID."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from quantdesk.backtest.models import BORROW, SPREAD, Kind, Setup, State
from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.optimize.models import Attempt, Optimization, Report, Walk, Wish
from quantdesk.optimize.search import MOST_TRIALS, Method
from quantdesk.optimize.sensitivity import Heatmap, Influence, Steadiness
from quantdesk.optimize.service import OptimizeService
from quantdesk.validation.statistics import Overfitting

_Share = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
_Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)]


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: UUID
    start: date
    end: date
    names: list[str] = Field(min_length=1, max_length=10)
    """The parameters that are searched."""
    method: Method = Method.RANDOM
    count: Annotated[int, Field(ge=2, le=MOST_TRIALS)] = 50
    seed: Annotated[int, Field(ge=0, le=2**31)] = 1
    values: dict[str, bool | int | float | str] = Field(default={}, max_length=50)
    """Of the other parameters. What is missing has the value from the strategy."""
    cash: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] = Decimal(100_000)
    kind: Kind = Kind.EVENT
    cost_multiple: _Share = Decimal(1)
    spread: _Share = SPREAD
    borrow_rate: _Share = BORROW
    price_list: Literal["alpaca", "ibkr"] = "alpaca"

    def wish(self) -> Wish:
        search = {"names", "method", "count", "seed"}
        setup = Setup(**self.model_dump(exclude=search))
        return Wish(setup, self.method, tuple(self.names), self.count, self.seed)


class SearchView(BaseModel):
    id: UUID
    version_id: UUID
    start: date
    end: date
    kind: Kind
    cost_multiple: Decimal
    method: Method
    names: list[str]
    count: int
    seed: int
    values: dict[str, Any]
    state: State
    progress: float
    problem: str
    asked_at: datetime
    finished_at: datetime | None


class ReportView(BaseModel):
    attempts: list[Attempt]
    best: int | None
    trials: int
    """All attempts with this strategy until then. A good result among many can be luck."""
    deflated: float | None
    overfitting: Overfitting | None
    steadiness: Steadiness | None
    influence: list[Influence]
    walk: Walk | None
    data: dict[str, str]
    notes: list[str]


class FoundView(BaseModel):
    search: SearchView
    report: ReportView | None


def _view(item: Optimization) -> SearchView:
    wish = item.setup
    setup = wish.setup
    return SearchView(
        id=item.id, version_id=setup.version_id, start=setup.start, end=setup.end, kind=setup.kind,
        cost_multiple=setup.cost_multiple, method=wish.method, names=list(wish.names), count=wish.count,
        seed=wish.seed, values=dict(setup.values), state=item.state, progress=item.progress,
        problem=item.problem, asked_at=item.asked_at, finished_at=item.finished_at,
    )  # fmt: skip


def _report(found: Report) -> ReportView:
    return ReportView(
        attempts=list(found.attempts), best=found.best, trials=found.trials, deflated=found.deflated,
        overfitting=found.overfitting, steadiness=found.steadiness, influence=list(found.influence),
        walk=found.walk, data=dict(found.data), notes=list(found.notes),
    )  # fmt: skip


def optimizations_router(service: OptimizeService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/optimizations", tags=["optimizations"])

    @router.post("", status_code=202)
    @requires(Permission.RESEARCH)
    async def ask(body: SearchBody, request: Request, key: _Key) -> SearchView:
        """Tries many settings on prices before those of the final test. Every one of them is counted."""
        person = cast(Principal, request.state.principal).user_id
        return _view(await service.ask(body.wish(), by=person, key=key))

    @router.get("")
    @requires(Permission.VIEW)
    async def newest(
        version_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[SearchView]:
        return [_view(item) for item in await service.newest(version_id, limit)]

    @router.get("/{search_id}")
    @requires(Permission.VIEW)
    async def report(search_id: UUID) -> FoundView:
        item = await service.get(search_id)
        return FoundView(search=_view(item), report=None if item.result is None else _report(item.result))

    @router.get("/{search_id}/heatmap")
    @requires(Permission.VIEW)
    async def heatmap(search_id: UUID, across: str, down: str) -> Heatmap:
        """The scores for each pair of values of two parameters. Empty places were not tried."""
        return await service.map(search_id, across, down)

    @router.post("/{search_id}/stop")
    @requires(Permission.RESEARCH)
    async def stop(search_id: UUID) -> SearchView:
        return _view(await service.stop(search_id))

    return router
