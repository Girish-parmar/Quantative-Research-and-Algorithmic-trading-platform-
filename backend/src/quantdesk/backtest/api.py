"""Routes for backtests. A test runs later in the research process, so the answer is its ID."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from quantdesk.backtest.models import BORROW, SPREAD, Backtest, Kind, Result, Setup, State
from quantdesk.backtest.service import BacktestService
from quantdesk.core.domain import Permission, Principal, Side, requires
from quantdesk.performance.models import Metrics, TradeStats

_Share = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class BacktestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: UUID
    start: date
    end: date
    cash: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] = Decimal(100_000)
    values: dict[str, bool | int | float | str] = Field(default={}, max_length=50)
    kind: Kind = Kind.EVENT
    cost_multiple: _Share = Decimal(1)
    spread: _Share = SPREAD
    borrow_rate: _Share = BORROW
    price_list: Literal["alpaca", "ibkr"] = "alpaca"


class SetupView(BaseModel):
    version_id: UUID
    start: date
    end: date
    cash: Decimal
    values: dict[str, Any]
    kind: Kind
    cost_multiple: Decimal
    spread: Decimal
    borrow_rate: Decimal
    price_list: str


class BacktestView(BaseModel):
    id: UUID
    setup: SetupView
    state: State
    progress: float
    problem: str
    code_version: str
    limits_hash: str
    asked_by: UUID
    asked_at: datetime
    finished_at: datetime | None
    trials: int
    """All attempts with this strategy until now. A good result among many can be luck."""


class MetricsView(BaseModel):
    days: int
    total_return: float | None
    yearly_return: float | None
    yearly_volatility: float | None
    sharpe: float | None
    sharpe_range: tuple[float, float] | None
    largest_fall: float | None
    evidence: str
    """How strong it is: a good result of a few trades or days can be luck."""
    reasons: list[str]


class TradesView(BaseModel):
    trades: int
    open_trades: int
    win_rate: float | None
    win_rate_range: tuple[float, float] | None
    average: Decimal | None
    average_range: tuple[float, float] | None
    profit_factor: float | None
    longest_losing_streak: int
    average_time: timedelta | None
    evidence: str
    """How strong it is: a good result of a few trades or days can be luck."""
    reasons: list[str]


class CostsView(BaseModel):
    fees: Decimal
    slippage: Decimal
    borrowing: Decimal


class DayView(BaseModel):
    day: date
    equity: float
    benchmark: float


class TradeView(BaseModel):
    symbol: str
    side: Side
    opened_at: datetime
    closed_at: datetime | None
    result: Decimal | None
    paid: Decimal
    fees: Decimal


class ResultView(BaseModel):
    metrics: MetricsView
    benchmark: MetricsView
    """Buying the same instruments in equal parts and holding them."""
    trades: TradesView
    costs: CostsView
    orders: int
    refused: dict[str, int]
    notes: list[str]
    data: dict[str, str]
    days: list[DayView]
    lines: list[TradeView]


class ReportView(BaseModel):
    backtest: BacktestView
    result: ResultView | None


def _view(item: Backtest, trials: int) -> BacktestView:
    setup = item.setup
    return BacktestView(
        id=item.id,
        setup=SetupView(
            version_id=setup.version_id,
            start=setup.start,
            end=setup.end,
            cash=setup.cash,
            values=dict(setup.values),
            kind=setup.kind,
            cost_multiple=setup.cost_multiple,
            spread=setup.spread,
            borrow_rate=setup.borrow_rate,
            price_list=setup.price_list,
        ),
        state=item.state,
        progress=item.progress,
        problem=item.problem,
        code_version=item.code_version,
        limits_hash=item.limits_hash,
        asked_by=item.asked_by,
        asked_at=item.asked_at,
        finished_at=item.finished_at,
        trials=trials,
    )


def metrics_view(found: Metrics) -> MetricsView:
    return MetricsView(
        days=found.days,
        total_return=found.total_return,
        yearly_return=found.yearly_return,
        yearly_volatility=found.yearly_volatility,
        sharpe=found.sharpe,
        sharpe_range=found.sharpe_range,
        largest_fall=found.drawdown.largest if found.drawdown else None,
        evidence=found.evidence.strength,
        reasons=list(found.evidence.reasons),
    )


def trades_view(found: TradeStats) -> TradesView:
    return TradesView(
        trades=found.trades,
        open_trades=found.open_trades,
        win_rate=found.win_rate,
        win_rate_range=found.win_rate_range,
        average=found.expectancy,
        average_range=found.expectancy_range,
        profit_factor=found.profit_factor,
        longest_losing_streak=found.longest_losing_streak,
        average_time=found.average_time,
        evidence=found.evidence.strength,
        reasons=list(found.evidence.reasons),
    )


def _result(found: Result) -> ResultView:
    return ResultView(
        metrics=metrics_view(found.metrics),
        benchmark=metrics_view(found.benchmark),
        trades=trades_view(found.trades),
        costs=CostsView(fees=found.fees, slippage=found.slippage, borrowing=found.borrowing),
        orders=found.orders,
        refused=dict(found.refused),
        notes=list(found.notes),
        data=dict(found.data),
        days=[
            DayView(day=value.day, equity=value.equity, benchmark=other)
            for value, other in zip(found.days, found.benchmark_days, strict=True)
        ],
        lines=[
            TradeView(
                symbol=line.symbol,
                side=line.side,
                opened_at=line.opened_at,
                closed_at=line.closed_at,
                result=line.result,
                paid=line.paid,
                fees=line.fees,
            )
            for line in found.lines
        ],
    )


def backtests_router(service: BacktestService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/backtests", tags=["backtests"])

    async def view(item: Backtest) -> BacktestView:
        return _view(item, await service.attempts(item.setup.version_id))

    @router.post("", status_code=202)
    @requires(Permission.RESEARCH)
    async def ask(
        body: BacktestBody,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)],
    ) -> BacktestView:
        """Costs of 0, 1, 2 or 3 times the usual ones show how much the result depends on them."""
        person = cast(Principal, request.state.principal).user_id
        return await view(await service.ask(Setup(**body.model_dump()), by=person, key=key))

    @router.get("")
    @requires(Permission.VIEW)
    async def newest(
        version_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[BacktestView]:
        found = await service.newest(version_id, limit)
        counts = {key: await service.attempts(key) for key in {item.setup.version_id for item in found}}
        return [_view(item, counts[item.setup.version_id]) for item in found]

    @router.get("/{backtest_id}")
    @requires(Permission.VIEW)
    async def report(backtest_id: UUID) -> ReportView:
        item = await service.get(backtest_id)
        return ReportView(
            backtest=await view(item), result=None if item.result is None else _result(item.result)
        )

    @router.post("/{backtest_id}/stop")
    @requires(Permission.RESEARCH)
    async def stop(backtest_id: UUID) -> BacktestView:
        return await view(await service.stop(backtest_id))

    return router
