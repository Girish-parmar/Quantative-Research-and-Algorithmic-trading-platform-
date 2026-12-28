"""Routes for broker connections. A stored login is never sent back."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from quantdesk.brokers.models import BrokerName, BrokerOrder, Connection, Status
from quantdesk.brokers.service import BrokerService
from quantdesk.core.domain import Mode, OrderState, Permission, Principal, Side, requires

_Text = Annotated[SecretStr, Field(min_length=1, max_length=200)]


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    broker: BrokerName
    login: Annotated[dict[Annotated[str, Field(max_length=30)], _Text], Field(max_length=6)]
    """What each broker needs, for example `cash` for the simulated one."""


class ConnectionView(BaseModel):
    account_id: UUID
    broker: BrokerName
    mode: Mode
    connected_at: datetime
    locked: bool
    capabilities: dict[str, object]


class MoneyView(BaseModel):
    equity: Decimal
    cash: Decimal
    currency: str
    trading_blocked: bool
    reason: str


class PositionView(BaseModel):
    instrument_id: UUID | None
    symbol: str
    quantity: Decimal
    average_price: Decimal | None
    price: Decimal | None


class BrokerLegView(BaseModel):
    instrument_id: UUID
    side: Side
    quantity: Decimal
    filled: Decimal


class BrokerOrderView(BaseModel):
    client_order_id: str
    state: OrderState
    limit_price: Decimal | None
    updated_at: datetime
    legs: list[BrokerLegView]


class StatusView(BaseModel):
    connection: ConnectionView
    problem: str
    account: MoneyView | None
    positions: list[PositionView]
    open_orders: list[BrokerOrderView]


def _connection(item: Connection) -> ConnectionView:
    return ConnectionView(
        account_id=item.account_id,
        broker=item.broker,
        mode=item.mode,
        connected_at=item.connected_at,
        locked=item.locked,
        capabilities=dict(item.capabilities),
    )


def _order(item: BrokerOrder) -> BrokerOrderView:
    return BrokerOrderView(
        client_order_id=item.client_order_id,
        state=item.state,
        limit_price=item.limit_price,
        updated_at=item.updated_at,
        legs=[
            BrokerLegView(instrument_id=leg.instrument_id, side=leg.side, quantity=leg.quantity, filled=done)
            for leg, done in zip(item.legs, item.filled, strict=True)
        ],
    )


def _status(item: Status) -> StatusView:
    money = item.account
    return StatusView(
        connection=_connection(item.connection),
        problem=item.problem,
        account=None
        if money is None
        else MoneyView(
            equity=money.equity,
            cash=money.cash,
            currency=money.currency,
            trading_blocked=money.trading_blocked,
            reason=money.reason,
        ),
        positions=[
            PositionView(
                instrument_id=held.instrument_id,
                symbol=held.symbol,
                quantity=held.quantity,
                average_price=held.average_price,
                price=held.price,
            )
            for held in item.positions
        ],
        open_orders=[_order(order) for order in item.orders],
    )


def brokers_router(brokers: BrokerService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/brokers", tags=["brokers"])

    @router.get("")
    @requires(Permission.VIEW)
    async def connections() -> list[ConnectionView]:
        return [_connection(item) for item in await brokers.connections()]

    @router.put("/{account_id}")
    @requires(Permission.MANAGE_BROKERS)
    async def connect(account_id: UUID, body: ConnectBody, request: Request) -> ConnectionView:
        by = cast(Principal, request.state.principal).user_id
        login = {name: value.get_secret_value() for name, value in body.login.items()}
        return _connection(await brokers.connect(account_id, body.broker, login, by=by))

    @router.delete("/{account_id}", status_code=204)
    @requires(Permission.MANAGE_BROKERS)
    async def disconnect(account_id: UUID) -> None:
        await brokers.disconnect(account_id)

    @router.get("/{account_id}/status")
    @requires(Permission.VIEW)
    async def status(account_id: UUID) -> StatusView:
        return _status(await brokers.status(account_id))

    return router
