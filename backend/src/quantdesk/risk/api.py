"""Routes to look at limits and decisions. No route changes a limit: they are in the owner's own file."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel

from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import Mode, Permission, Side, requires
from quantdesk.risk.models import Decision, Outcome, RiskSnapshot
from quantdesk.risk.rules.portfolio_rules import usage
from quantdesk.risk.service import RiskService

type Snapshots = Callable[[UUID], Awaitable[RiskSnapshot]]


class LimitsView(BaseModel):
    file: str = "config/risk_limits.toml"
    order: OrderLimits
    limits: RiskLimits


class LegView(BaseModel):
    instrument_id: UUID
    side: Side
    quantity: Decimal
    opens_position: bool


class RuleView(BaseModel):
    rule: str
    outcome: Outcome
    units: int
    reason: str


class DecisionView(BaseModel):
    id: UUID
    account_id: UUID
    intent_id: UUID
    strategy_version_id: UUID
    trace_id: str
    mode: Mode
    purpose: str
    legs: list[LegView]
    limit_price: Decimal | None
    outcome: Outcome
    units: int
    reduces_risk: bool
    rules: list[RuleView]
    decided_at: datetime


class UseView(BaseModel):
    rule: str
    used: Decimal | None
    limit: Decimal
    is_count: bool


class UsageView(BaseModel):
    as_of: datetime
    blocked: list[str]
    """Why no new position may begin now."""
    uses: list[UseView]


def _view(item: Decision) -> DecisionView:
    intent = item.intent
    return DecisionView(
        id=item.id,
        account_id=intent.account_id,
        intent_id=intent.intent_id,
        strategy_version_id=intent.strategy_version_id,
        trace_id=intent.trace_id,
        mode=intent.mode,
        purpose=intent.purpose,
        legs=[
            LegView(
                instrument_id=leg.instrument_id,
                side=leg.side,
                quantity=leg.quantity,
                opens_position=leg.opens_position,
            )
            for leg in intent.legs
        ],
        limit_price=intent.limit_price,
        outcome=item.outcome,
        units=item.units,
        reduces_risk=item.reduces_risk,
        rules=[
            RuleView(rule=r.rule, outcome=r.outcome, units=r.units, reason=r.reason) for r in item.results
        ],
        decided_at=item.decided_at,
    )


def risk_router(
    service: RiskService, order: OrderLimits, limits: RiskLimits, snapshot: Snapshots
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/risk", tags=["risk"])

    @router.get("/limits")
    @requires(Permission.VIEW)
    async def read_limits() -> LimitsView:
        return LimitsView(order=order, limits=limits)

    @router.get("/usage/{account_id}")
    @requires(Permission.VIEW)
    async def read_usage(account_id: UUID) -> UsageView:
        now = await snapshot(account_id)
        return UsageView(
            as_of=now.as_of,
            blocked=list(now.blocked),
            uses=[
                UseView(rule=use.rule, used=use.used, limit=use.limit, is_count=use.is_count)
                for use in usage(now, limits)
            ],
        )

    @router.get("/decisions")
    @requires(Permission.VIEW)
    async def decisions(
        account_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 100
    ) -> list[DecisionView]:
        return [_view(item) for item in await service.newest(account_id, limit)]

    return router
