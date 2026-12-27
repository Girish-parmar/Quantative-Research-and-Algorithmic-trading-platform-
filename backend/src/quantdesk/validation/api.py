"""Routes for checks and final tests. They run later in the research process, so the answer is an ID."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from quantdesk.backtest.api import CostsView, MetricsView, TradesView, metrics_view, trades_view
from quantdesk.backtest.models import BORROW, SPREAD, Setup, State
from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.validation.gates import Gate
from quantdesk.validation.models import Beside, CostLine, FinalPeriod, Purpose, Trial, Validation, Verdict
from quantdesk.validation.service import ValidationService
from quantdesk.validation.statistics import Outcomes, Overfitting

_Share = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
_Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)]


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: UUID
    start: date
    end: date
    cash: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] = Decimal(100_000)
    values: dict[str, bool | int | float | str] = Field(default={}, max_length=50)
    spread: _Share = SPREAD
    borrow_rate: _Share = BORROW
    price_list: Literal["alpaca", "ibkr"] = "alpaca"


class CheckView(BaseModel):
    id: UUID
    purpose: Purpose
    check_id: UUID | None
    version_id: UUID
    values: dict[str, Any]
    start: date
    end: date
    state: State
    progress: float
    problem: str
    asked_at: datetime
    finished_at: datetime | None


class VerdictView(BaseModel):
    passed: bool
    gates: list[Gate]
    trials: int
    """All attempts with this strategy until then, also failed ones."""
    metrics: MetricsView
    benchmark: MetricsView
    trades: TradesView
    costs: CostsView
    other_costs: list[CostLine]
    beside: list[Beside]
    overfitting: Overfitting | None
    outcomes: Outcomes | None
    data: dict[str, str]
    notes: list[str]


class ReportView(BaseModel):
    check: CheckView
    verdict: VerdictView | None


class TrialView(BaseModel):
    id: UUID
    version_id: UUID
    values: str
    start: date
    end: date
    kind: str
    source_id: UUID
    state: str
    problem: str
    trades: int | None
    total_return: float | None
    begun_at: datetime


class PeriodView(BaseModel):
    first_day: date
    last_day: date
    is_used: bool
    used_by: UUID | None
    used_at: datetime | None


def _view(item: Validation) -> CheckView:
    wish = item.setup
    setup = wish.setup
    return CheckView(
        id=item.id, purpose=wish.purpose, check_id=wish.check_id, version_id=setup.version_id,
        values=dict(setup.values), start=setup.start, end=setup.end, state=item.state,
        progress=item.progress, problem=item.problem, asked_at=item.asked_at, finished_at=item.finished_at,
    )  # fmt: skip


def _verdict(found: Verdict) -> VerdictView:
    return VerdictView(
        passed=found.passed, gates=list(found.gates), trials=found.trials,
        metrics=metrics_view(found.metrics), benchmark=metrics_view(found.benchmark),
        trades=trades_view(found.trades),
        costs=CostsView(fees=found.fees, slippage=found.slippage, borrowing=found.borrowing),
        other_costs=list(found.costs), beside=list(found.beside), overfitting=found.overfitting,
        outcomes=found.outcomes, data=dict(found.data), notes=list(found.notes),
    )  # fmt: skip


def _trial(item: Trial) -> TrialView:
    names = TrialView.model_fields
    return TrialView(**{name: getattr(item, name) for name in names})


def _period(item: FinalPeriod) -> PeriodView:
    return PeriodView(
        first_day=item.first_day, last_day=item.last_day, is_used=item.used_by is not None,
        used_by=item.used_by, used_at=item.used_at,
    )  # fmt: skip


def validations_router(service: ValidationService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/validations", tags=["validations"])

    @router.post("", status_code=202)
    @requires(Permission.RESEARCH)
    async def ask(body: CheckBody, request: Request, key: _Key) -> CheckView:
        """Compares a strategy with all pass marks, on prices before those of its final test."""
        person = cast(Principal, request.state.principal).user_id
        return _view(await service.ask(Setup(**body.model_dump()), by=person, key=key))

    @router.post("/{check_id}/final", status_code=202)
    @requires(Permission.RESEARCH)
    async def final(check_id: UUID, request: Request, key: _Key) -> CheckView:
        """The final test, once for each strategy. It needs a check that was passed."""
        person = cast(Principal, request.state.principal).user_id
        return _view(await service.ask_final(check_id, by=person, key=key))

    @router.get("")
    @requires(Permission.VIEW)
    async def newest(
        version_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[CheckView]:
        return [_view(item) for item in await service.newest(version_id, limit)]

    @router.get("/trials/{version_id}")
    @requires(Permission.VIEW)
    async def trials(version_id: UUID) -> list[TrialView]:
        """Every attempt with this strategy, in all versions."""
        return [_trial(item) for item in await service.trials(version_id)]

    @router.get("/final-period/{version_id}")
    @requires(Permission.VIEW)
    async def period(version_id: UUID) -> PeriodView | None:
        """Nothing if there was no test with this strategy yet."""
        found = await service.period(version_id)
        return _period(found) if found else None

    @router.get("/{check_id}")
    @requires(Permission.VIEW)
    async def report(check_id: UUID) -> ReportView:
        item = await service.get(check_id)
        return ReportView(check=_view(item), verdict=None if item.result is None else _verdict(item.result))

    @router.post("/{check_id}/stop")
    @requires(Permission.RESEARCH)
    async def stop(check_id: UUID) -> CheckView:
        return _view(await service.stop(check_id))

    return router
