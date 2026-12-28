"""Routes for results. They say how much a number shows, and never promise anything."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from quantdesk.core.domain import Permission, requires
from quantdesk.performance.models import ClosedTrade, Report, Strength
from quantdesk.performance.service import PerformanceService


class _View(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class EvidenceView(_View):
    strength: Strength
    reasons: list[str]


class DrawdownView(_View):
    largest: float
    now: float
    longest_days: int


class MetricsView(_View):
    first_day: date | None
    last_day: date | None
    days: int
    total_return: float | None
    yearly_return: float | None
    yearly_volatility: float | None
    sharpe: float | None
    sharpe_range: tuple[float, float] | None
    sortino: float | None
    drawdown: DrawdownView | None
    value_at_risk: float | None
    expected_shortfall: float | None
    risk_free: float
    evidence: EvidenceView


class TradeStatsView(_View):
    trades: int
    open_trades: int
    wins: int
    losses: int
    win_rate: float | None
    win_rate_range: tuple[float, float] | None
    average_win: Decimal | None
    average_loss: Decimal | None
    expectancy: Decimal | None
    expectancy_range: tuple[float, float] | None
    t_statistic: float | None
    profit_factor: float | None
    largest_win: Decimal | None
    largest_loss: Decimal | None
    longest_losing_streak: int
    average_time: timedelta | None
    result: Decimal
    fees: Decimal
    evidence: EvidenceView


class PartView(_View):
    strategy_version_id: UUID | None
    closed_profit: Decimal
    open_profit: Decimal | None
    dividends: Decimal
    fees: Decimal
    corrections: Decimal
    total: Decimal | None


class SplitView(_View):
    parts: list[PartView]
    interest: Decimal
    account_fees: Decimal
    account_corrections: Decimal
    before_costs: Decimal | None
    total: Decimal | None


class ReportView(_View):
    account_id: UUID
    as_of: datetime
    metrics: MetricsView
    trades: TradeStatsView
    split: SplitView


class TradeView(BaseModel):
    id: UUID
    strategy_version_id: UUID | None
    entry_id: UUID | None
    opened_at: datetime
    closed_at: datetime | None
    instrument_ids: list[UUID]
    result: Decimal | None
    fees: Decimal
    dividends: Decimal
    best: Decimal | None
    worst: Decimal | None
    prices: int
    """How many moments the best and worst come from."""


class DayView(BaseModel):
    """Nothing means that a price was missing on that day. It is never zero."""

    day: date
    at: datetime | None
    equity: Decimal | None
    deposits: Decimal | None


def _report(item: Report) -> ReportView:
    return ReportView.model_validate(item)


def _trade(item: ClosedTrade) -> TradeView:
    trade, found = item.trade, item.excursion
    return TradeView(
        id=trade.id,
        strategy_version_id=trade.strategy_version_id,
        entry_id=trade.entry_id,
        opened_at=trade.opened_at,
        closed_at=trade.closed_at,
        instrument_ids=sorted(trade.instruments),
        result=trade.result,
        fees=trade.fees,
        dividends=trade.dividends,
        best=found.best if found else None,
        worst=found.worst if found else None,
        prices=found.prices if found else 0,
    )


def performance_router(service: PerformanceService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/performance", tags=["performance"])

    @router.get("/{account_id}")
    @requires(Permission.VIEW)
    async def report(
        account_id: UUID,
        risk_free: Annotated[float, Query(ge=0, le=0.25)] = 0.0,
        strategy_version_id: UUID | None = None,
    ) -> ReportView:
        found = await service.report(account_id, risk_free=risk_free, strategy_version_id=strategy_version_id)
        return _report(found)

    @router.get("/{account_id}/days")
    @requires(Permission.VIEW)
    async def days(account_id: UUID) -> list[DayView]:
        """The value of the account after every trading day."""
        return [
            DayView(day=day, at=None, equity=None, deposits=None)
            if item is None
            else DayView(day=day, at=item.at, equity=item.equity, deposits=item.deposits)
            for day, item in await service.days(account_id)
        ]

    @router.get("/{account_id}/trades")
    @requires(Permission.VIEW)
    async def trades(account_id: UUID, newest: Annotated[int, Query(ge=1, le=500)] = 100) -> list[TradeView]:
        return [_trade(item) for item in await service.closed_trades(account_id, newest=newest)]

    return router
