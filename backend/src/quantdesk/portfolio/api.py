"""Routes for accounts. Money and positions change only through the ledger."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Mode, Permission, Principal, requires
from quantdesk.core.ids import new_trace_id
from quantdesk.portfolio.models import Account, AccountValue, Book, Details, Kind, Saved
from quantdesk.portfolio.service import PortfolioService

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Amount = Annotated[Decimal, Field(max_digits=20, decimal_places=8)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountBody(_Body):
    name: Name


class DepositBody(_Body):
    amount: Amount
    reference: Reference
    """Sending the same one again changes nothing."""


class CorrectionBody(_Body):
    reference: Reference
    reason: Reason
    instrument_id: UUID | None = None
    strategy_version_id: UUID | None = None
    quantity: Amount = Decimal(0)
    amount: Amount = Decimal(0)


class AccountView(BaseModel):
    id: UUID
    name: str
    mode: Mode
    created_at: datetime


class HeldView(BaseModel):
    instrument_id: UUID
    strategy_version_id: UUID | None
    symbol: str
    quantity: Decimal
    average_price: Decimal
    cost: Decimal
    price: Decimal | None
    priced_at: datetime | None
    value: Decimal | None
    open_profit: Decimal | None


class GreeksView(BaseModel):
    underlying_id: UUID
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None


class ValueView(BaseModel):
    account_id: UUID
    as_of: datetime
    cash: Decimal
    equity: Decimal | None
    open_profit: Decimal | None
    closed_profit: Decimal
    fees: Decimal
    dividends: Decimal
    interest: Decimal
    corrections: Decimal
    deposits: Decimal
    fills_without_fees: int
    held: list[HeldView]
    greeks: list[GreeksView]


class DifferenceView(BaseModel):
    instrument_id: UUID
    strategy_version_id: UUID | None
    saved: Decimal
    ledger: Decimal


class ProofView(BaseModel):
    """What the lines of the ledger say when they are added up one by one."""

    lines: int
    books: dict[Book, Decimal]
    differences: list[DifferenceView]


class EntryView(BaseModel):
    book: Book
    amount: Decimal
    instrument_id: UUID | None
    quantity: Decimal


class LedgerView(BaseModel):
    number: int
    kind: Kind
    at: datetime
    recorded_at: datetime
    reference: str
    trace_id: str
    reason: str
    instrument_id: UUID | None
    strategy_version_id: UUID | None
    quantity: Decimal | None
    price: Decimal | None
    entries: list[EntryView]


def _account(item: Account) -> AccountView:
    return AccountView(id=item.id, name=item.name, mode=item.mode, created_at=item.created_at)


def _value(item: AccountValue) -> ValueView:
    return ValueView(
        account_id=item.account_id,
        as_of=item.as_of,
        cash=item.cash,
        equity=item.equity,
        open_profit=item.open_profit,
        closed_profit=item.closed_profit,
        fees=item.fees,
        dividends=item.dividends,
        interest=item.interest,
        corrections=item.corrections,
        deposits=item.deposits,
        fills_without_fees=item.fills_without_fees,
        held=[
            HeldView(
                instrument_id=held.holder.instrument_id,
                strategy_version_id=held.holder.strategy_version_id,
                symbol=held.symbol,
                quantity=held.quantity,
                average_price=held.average_price,
                cost=held.cost,
                price=held.price,
                priced_at=held.priced_at,
                value=held.value,
                open_profit=held.open_profit,
            )
            for held in item.held
        ],
        greeks=[
            GreeksView(
                underlying_id=underlying, delta=part.delta, gamma=part.gamma, theta=part.theta, vega=part.vega
            )
            for underlying, part in item.greeks.items()
        ],
    )


def _saved(item: Saved) -> LedgerView:
    change, details = item.change, item.change.details
    return LedgerView(
        number=item.number,
        kind=change.kind,
        at=details.at,
        recorded_at=item.recorded_at,
        reference=details.reference,
        trace_id=details.trace_id,
        reason=details.reason,
        instrument_id=change.instrument_id,
        strategy_version_id=details.strategy_version_id,
        quantity=change.quantity,
        price=change.price,
        entries=[
            EntryView(
                book=entry.book,
                amount=entry.amount,
                instrument_id=entry.holder.instrument_id if entry.holder else None,
                quantity=entry.quantity,
            )
            for entry in change.entries
        ],
    )


def _person(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def portfolio_router(service: PortfolioService, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])

    @router.get("")
    @requires(Permission.VIEW)
    async def accounts() -> list[AccountView]:
        return [_account(item) for item in await service.accounts()]

    @router.post("")
    @requires(Permission.TRADE)
    async def open_account(body: AccountBody, request: Request) -> AccountView:
        """Always a paper account."""
        return _account(await service.open_account(body.name, Mode.PAPER, by=_person(request)))

    @router.get("/{account_id}")
    @requires(Permission.VIEW)
    async def value(account_id: UUID) -> ValueView:
        return _value(await service.value(account_id))

    @router.get("/{account_id}/proof")
    @requires(Permission.VIEW)
    async def proof(account_id: UUID) -> ProofView:
        found = await service.proof(account_id)
        return ProofView(
            lines=found.lines,
            books=found.books,
            differences=[
                DifferenceView(
                    instrument_id=item.holder.instrument_id,
                    strategy_version_id=item.holder.strategy_version_id,
                    saved=item.saved.quantity,
                    ledger=item.ledger.quantity,
                )
                for item in found.differences
            ],
        )

    @router.get("/{account_id}/ledger")
    @requires(Permission.VIEW)
    async def history(
        account_id: UUID, newest: Annotated[int, Query(ge=1, le=1_000)] = 100
    ) -> list[LedgerView]:
        return [_saved(item) for item in await service.history(account_id, newest=newest)]

    @router.post("/{account_id}/deposits")
    @requires(Permission.TRADE)
    async def deposit(account_id: UUID, body: DepositBody, request: Request) -> LedgerView:
        """Paper money. An amount below zero takes it out again."""
        details = Details(
            clock.now(), f"deposit/{body.reference}", new_trace_id(clock), recorded_by=_person(request)
        )
        return _saved(await service.deposit(account_id, body.amount, details))

    @router.post("/{account_id}/corrections")
    @requires(Permission.MANAGE_BROKERS)
    async def correct(account_id: UUID, body: CorrectionBody, request: Request) -> LedgerView:
        details = Details(
            clock.now(),
            f"correction/{body.reference}",
            new_trace_id(clock),
            body.strategy_version_id,
            reason=body.reason,
            recorded_by=_person(request),
        )
        return _saved(
            await service.correct(
                account_id,
                details,
                instrument_id=body.instrument_id,
                quantity=body.quantity,
                amount=body.amount,
            )
        )

    return router
