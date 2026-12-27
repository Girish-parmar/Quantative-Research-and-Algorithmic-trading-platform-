"""Routes for plans that divide money. A plan is a proposal and never trades."""

from datetime import date, datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.portfolio_opt.methods import Method
from quantdesk.portfolio_opt.models import Item, ItemKind, Line, Plan, Wish
from quantdesk.portfolio_opt.service import MOST_ITEMS, PlanService


class ItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ItemKind
    id: UUID


class PlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ItemBody] = Field(min_length=2, max_length=MOST_ITEMS)
    start: date
    end: date
    methods: list[Method] = Field(default=list(Method), max_length=len(Method))
    """Equal weight is always added."""
    total: Annotated[float, Field(gt=0, le=1)] | None = None
    """How much of the money may be used. Your limits can only make it less."""
    cost_rate: Annotated[float, Field(ge=0, le=0.1)] = 0.0005
    source: Annotated[str, Field(min_length=1, max_length=40)] = "alpaca"
    prices: Literal["split", "all"] = "split"

    def wish(self) -> Wish:
        return Wish(
            tuple(Item(item.kind, item.id) for item in self.items), self.start, self.end,
            tuple(self.methods), self.total, self.cost_rate, self.source, self.prices,
        )  # fmt: skip


class PlanLineView(BaseModel):
    method: Method
    weights: dict[str, float]
    cash: float
    risk_shares: dict[str, float]
    days: int
    total_return: float | None
    yearly_volatility: float | None
    sharpe: float | None
    sharpe_range: tuple[float, float] | None
    largest_fall: float | None
    turnover: float
    costs: float
    changes: int
    """How often it chose again."""


class PlanView(BaseModel):
    id: UUID
    start: date
    end: date
    each: float
    total: float
    """The limits that were used."""
    lines: list[PlanLineView]
    """Equal weight is the first one."""
    data: dict[str, str]
    notes: list[str]
    asked_at: datetime


def _line(names: tuple[str, ...], found: Line) -> PlanLineView:
    past = found.past
    return PlanLineView(
        method=found.method, weights=dict(zip(names, found.weights, strict=True)), cash=found.cash,
        risk_shares=dict(zip(names, found.risk_shares, strict=True)), days=past.days,
        total_return=past.total_return, yearly_volatility=past.yearly_volatility, sharpe=past.sharpe,
        sharpe_range=past.sharpe_range, largest_fall=past.drawdown.largest if past.drawdown else None,
        turnover=found.turnover, costs=found.costs, changes=len(found.choices),
    )  # fmt: skip


def _view(item: Plan) -> PlanView:
    return PlanView(
        id=item.id, start=item.wish.start, end=item.wish.end, each=item.each, total=item.total,
        lines=[_line(item.names, line) for line in item.lines], data=dict(item.data),
        notes=list(item.notes), asked_at=item.asked_at,
    )  # fmt: skip


def plans_router(service: PlanService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/portfolio-plans", tags=["portfolio plans"])

    @router.post("")
    @requires(Permission.RESEARCH)
    async def make(
        body: PlanBody,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=60)],
    ) -> PlanView:
        """Compares ways to divide money under the owner's limits. Nothing is bought or sold."""
        person = cast(Principal, request.state.principal).user_id
        return _view(await service.make(body.wish(), by=person, key=key))

    @router.get("")
    @requires(Permission.VIEW)
    async def newest(limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[PlanView]:
        return [_view(item) for item in await service.newest(limit)]

    @router.get("/{plan_id}")
    @requires(Permission.VIEW)
    async def report(plan_id: UUID) -> PlanView:
        return _view(await service.get(plan_id))

    return router
