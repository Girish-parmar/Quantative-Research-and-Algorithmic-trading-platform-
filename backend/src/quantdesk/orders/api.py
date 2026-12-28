"""Routes to follow and stop orders. No route makes one: orders come from strategies, through risk."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from quantdesk.core.domain import Mode, OrderState, Permission, Principal, Side, requires
from quantdesk.orders.models import Check, Problem, SavedOrder
from quantdesk.orders.service import OWNER_TIME, OrderService


class OrderLegView(BaseModel):
    instrument_id: UUID
    side: Side
    quantity: Decimal
    filled: Decimal
    opens_position: bool


class OrderView(BaseModel):
    client_order_id: str
    account_id: UUID
    strategy_version_id: UUID
    mode: Mode
    purpose: str
    state: OrderState
    reason: str
    limit_price: Decimal | None
    legs: list[OrderLegView]
    trace_id: str
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None
    cancel_asked: bool
    is_open: bool
    is_approved: bool
    """The owner agreed. It is sent after one more look of risk."""
    approve_until: datetime | None
    """Only for an order that waits for the owner."""


class EventView(BaseModel):
    at: datetime
    state: OrderState
    from_broker: bool
    text: str


class StoryView(BaseModel):
    order: OrderView
    events: list[EventView]


class FindingView(BaseModel):
    problem: Problem
    text: str
    subject: str
    ours: Decimal | None
    theirs: Decimal | None


class CheckView(BaseModel):
    at: datetime | None
    """None if there was no comparison yet."""
    agrees: bool
    findings: list[FindingView]


def _order(item: SavedOrder) -> OrderView:
    intent = item.intent
    return OrderView(
        client_order_id=item.id,
        account_id=intent.account_id,
        strategy_version_id=intent.strategy_version_id,
        mode=intent.mode,
        purpose=intent.purpose,
        state=item.state,
        reason=item.reason,
        limit_price=intent.limit_price,
        legs=[
            OrderLegView(
                instrument_id=leg.instrument_id,
                side=leg.side,
                quantity=leg.quantity,
                filled=done,
                opens_position=leg.opens_position,
            )
            for leg, done in zip(intent.legs, item.done, strict=True)
        ],
        trace_id=intent.trace_id,
        created_at=item.created_at,
        updated_at=item.updated_at,
        sent_at=item.sent_at,
        cancel_asked=item.cancel_asked,
        is_open=item.is_open,
        is_approved=item.approved_by is not None,
        approve_until=item.updated_at + OWNER_TIME
        if item.state is OrderState.WAITING_FOR_OWNER and item.approved_by is None
        else None,
    )


def _check(item: Check | None) -> CheckView:
    if item is None:
        return CheckView(at=None, agrees=False, findings=[])
    findings = [
        FindingView(problem=f.problem, text=f.text, subject=f.subject, ours=f.ours, theirs=f.theirs)
        for f in item.findings
    ]
    return CheckView(at=item.at, agrees=item.is_clean, findings=findings)


def orders_router(orders: OrderService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/orders", tags=["orders"])

    @router.get("")
    @requires(Permission.VIEW)
    async def newest(account_id: UUID, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[OrderView]:
        return [_order(item) for item in await orders.newest(account_id, limit)]

    @router.get("/checks/{account_id}")
    @requires(Permission.VIEW)
    async def last_check(account_id: UUID) -> CheckView:
        return _check(await orders.last_check(account_id))

    @router.get("/{client_order_id}")
    @requires(Permission.VIEW)
    async def story(client_order_id: str) -> StoryView:
        order, events = await orders.get(client_order_id), await orders.story(client_order_id)
        return StoryView(
            order=_order(order),
            events=[
                EventView(at=e.at, state=e.state, from_broker=e.from_broker, text=e.text) for e in events
            ],
        )

    @router.post("/{client_order_id}/cancel")
    @requires(Permission.TRADE)
    async def cancel(client_order_id: str) -> OrderView:
        await orders.get(client_order_id)
        return _order(await orders.ask_cancel(client_order_id))

    @router.post("/{client_order_id}/approve")
    @requires(Permission.MANAGE_BROKERS)
    async def approve(client_order_id: str, request: Request) -> OrderView:
        by = cast(Principal, request.state.principal).user_id
        return _order(await orders.approve(client_order_id, by=by))

    @router.post("/{client_order_id}/decline")
    @requires(Permission.TRADE)
    async def decline(client_order_id: str) -> OrderView:
        return _order(await orders.decline(client_order_id))

    return router
