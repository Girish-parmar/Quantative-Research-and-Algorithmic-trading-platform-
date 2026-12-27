"""Routes for models. Learning runs later in the research process, so the answer is its ID."""

from datetime import date, datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.features.models import FeatureKind, FeatureSpec
from quantdesk.ml.labels import LONGEST, LabelKind, LabelSpec
from quantdesk.ml.model_store import ModelState, SavedModel
from quantdesk.ml.models import Method, MethodLine, ModelRun, Period, Report, RunState, TradingLine, Wish
from quantdesk.ml.service import MOST_FEATURES, MOST_ITEMS, MOST_PARTS, MOST_SPREAD, ModelService

_Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)]


class FeatureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: FeatureKind
    bars: int = 1
    lag: int = 0
    indicator: str = ""
    version: str | None = None
    output: str = "value"
    parameters: dict[str, bool | int | float | str] = Field(default={}, max_length=20)


class LabelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: LabelKind = LabelKind.DIRECTION
    bars: Annotated[int, Field(ge=1, le=LONGEST)] = 5
    rise: Annotated[float, Field(gt=-1, lt=1)] = 0.0
    width: Annotated[float, Field(gt=0, le=10)] = 1.0


class LearnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument_ids: list[UUID] = Field(min_length=1, max_length=MOST_ITEMS)
    start: date
    end: date
    features: list[FeatureBody] = Field(min_length=1, max_length=MOST_FEATURES)
    label: LabelBody = LabelBody()
    methods: list[Method] = Field(
        default=[Method.LOGISTIC, Method.FOREST, Method.BOOSTING], min_length=1, max_length=len(Method)
    )
    """The dummy is always added. With a network the classic models are added too."""
    parts: Annotated[int, Field(ge=2, le=MOST_PARTS)] = 4
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 1
    source: Annotated[str, Field(min_length=1, max_length=40)] = "alpaca"
    prices: Literal["split", "all"] = "split"
    spread: Annotated[float, Field(ge=0, le=MOST_SPREAD)] = 0.0005
    """Only for agents. A guess, because the saved bars have no spread."""

    def wish(self) -> Wish:
        return Wish(
            tuple(self.instrument_ids), self.start, self.end,
            tuple(FeatureSpec(**item.model_dump()) for item in self.features),
            LabelSpec(**self.label.model_dump()), tuple(self.methods), self.parts, self.seed, self.source,
            self.prices, self.spread,
        )  # fmt: skip


class RunView(BaseModel):
    id: UUID
    instrument_ids: list[UUID]
    start: date
    end: date
    features: list[str]
    label: LabelSpec
    methods: list[Method]
    state: RunState
    progress: float
    problem: str
    asked_at: datetime
    finished_at: datetime | None


class LearnedView(BaseModel):
    lines: list[MethodLine]
    """The dummy is the first one."""
    trading: list[TradingLine]
    """Only for agents: nothing, holding, random trading, and then the agents. All after costs."""
    periods: list[Period]
    best: Method | None
    needed: float
    attempts: int
    """All models that were tried on these instruments and days. A good one among many can be luck."""
    rows: int
    up_share: float
    data: dict[str, str]
    notes: list[str]


class FoundView(BaseModel):
    run: RunView
    report: LearnedView | None


def _view(item: ModelRun) -> RunView:
    wish = item.wish
    return RunView(
        id=item.id, instrument_ids=list(wish.instrument_ids), start=wish.start, end=wish.end,
        features=[spec.name for spec in wish.features], label=wish.label, methods=list(wish.methods),
        state=item.state, progress=item.progress, problem=item.problem, asked_at=item.asked_at,
        finished_at=item.finished_at,
    )  # fmt: skip


def _learned(found: Report) -> LearnedView:
    return LearnedView(
        lines=list(found.lines), trading=list(found.trading), periods=list(found.periods),
        best=found.best, needed=found.needed, attempts=found.attempts, rows=found.rows,
        up_share=found.up_share, data=dict(found.data), notes=list(found.notes),
    )  # fmt: skip


class ModelView(BaseModel):
    """A saved model. It gives a number to conditions, and it can do nothing else."""

    id: UUID
    number: int
    run_id: UUID
    method: Method
    instrument_ids: list[UUID]
    features: list[str]
    first_day: date
    learned_until: datetime
    state: ModelState
    reason: str
    created_at: datetime
    changed_at: datetime | None


class RetireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, Field(min_length=1, max_length=300)]


def _saved(item: SavedModel) -> ModelView:
    wish = item.wish
    return ModelView(
        id=item.id, number=item.number, run_id=item.run_id, method=item.method,
        instrument_ids=list(wish.instrument_ids), features=[spec.name for spec in wish.features],
        first_day=wish.start, learned_until=item.learned_until, state=item.state, reason=item.reason,
        created_at=item.created_at, changed_at=item.changed_at,
    )  # fmt: skip


def models_router(service: ModelService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/models", tags=["models"])

    @router.post("/runs", status_code=202)
    @requires(Permission.RESEARCH)
    async def ask(body: LearnBody, request: Request, key: _Key) -> RunView:
        """Teaches models on prices before those of the final test, and compares them with a dummy."""
        person = cast(Principal, request.state.principal).user_id
        return _view(await service.ask(body.wish(), by=person, key=key))

    @router.get("/runs")
    @requires(Permission.VIEW)
    async def newest(limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[RunView]:
        return [_view(item) for item in await service.newest(limit)]

    @router.get("/runs/{run_id}")
    @requires(Permission.VIEW)
    async def report(run_id: UUID) -> FoundView:
        item = await service.get(run_id)
        return FoundView(run=_view(item), report=None if item.report is None else _learned(item.report))

    @router.get("")
    @requires(Permission.VIEW)
    async def models() -> list[ModelView]:
        """Every run whose best model passed has saved it here."""
        return [_saved(item) for item in await service.models()]

    @router.get("/{model_id}")
    @requires(Permission.VIEW)
    async def model(model_id: UUID) -> ModelView:
        return _saved(await service.model(model_id))

    @router.post("/{model_id}/retire")
    @requires(Permission.RESEARCH)
    async def retire(model_id: UUID, body: RetireBody) -> ModelView:
        return _saved(await service.retire(model_id, body.reason))

    @router.post("/runs/{run_id}/stop")
    @requires(Permission.RESEARCH)
    async def stop(run_id: UUID) -> RunView:
        return _view(await service.stop(run_id))

    return router
