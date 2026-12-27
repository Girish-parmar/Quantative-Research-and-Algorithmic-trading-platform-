"""Saved orders, their story, the trades of the broker and every comparison with it."""

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    cast,
    func,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base, Database
from quantdesk.core.domain import Fill, OrderIntent, OrderState, Purpose, Side
from quantdesk.orders.errors import OrderStateError, RecordsDifferError
from quantdesk.orders.lifecycle import FINAL
from quantdesk.orders.models import Check, Finding, Message, OrderEvent, Part, SavedOrder, Seen
from quantdesk.orders.ports import Edit

_SEEN = TypeAdapter(Seen)
_PART = TypeAdapter(Part)
_INTENT = TypeAdapter(OrderIntent)
_FINDINGS = TypeAdapter(tuple[Finding, ...])
_TIME = DateTime(timezone=True)


class OrderRow(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("mode = 'paper'", name="only_paper"),
        Index("ix_orders_account_state", "account_id", "state"),
        Index("ix_orders_account_sent_at", "account_id", "sent_at"),
        Index("ix_orders_entry_id", "entry_id"),
    )

    client_order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("portfolio_accounts.id"))
    strategy_version_id: Mapped[UUID] = mapped_column(Uuid)
    mode: Mapped[str] = mapped_column(String(10))
    purpose: Mapped[str] = mapped_column(String(20))
    trace_id: Mapped[str] = mapped_column(String(26), index=True)
    state: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer)
    intent: Mapped[dict[str, object]] = mapped_column(JSONB)
    filled: Mapped[list[str]] = mapped_column(JSONB)
    entry_id: Mapped[UUID | None] = mapped_column(Uuid)
    planned_loss: Mapped[Decimal | None] = mapped_column(Numeric)
    broker_order_id: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(_TIME)
    updated_at: Mapped[datetime] = mapped_column(_TIME)
    sent_at: Mapped[datetime | None] = mapped_column(_TIME)
    missing_since: Mapped[datetime | None] = mapped_column(_TIME)
    cancel_asked: Mapped[bool] = mapped_column(Boolean)
    cancel_told_at: Mapped[datetime | None] = mapped_column(_TIME)
    approved_by: Mapped[UUID | None] = mapped_column(Uuid)
    seen: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    part: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class OrderEventRow(Base):
    __tablename__ = "order_events"

    account_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    client_order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.client_order_id"), index=True)
    at: Mapped[datetime] = mapped_column(_TIME)
    state: Mapped[str] = mapped_column(String(20))
    from_broker: Mapped[bool] = mapped_column(Boolean)
    text: Mapped[str] = mapped_column(String(500))


class FillRow(Base):
    __tablename__ = "fills"

    account_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    broker_fill_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    client_order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.client_order_id"), index=True)
    instrument_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("instruments.id"))
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[Decimal] = mapped_column(Numeric)
    price: Mapped[Decimal] = mapped_column(Numeric)
    fees: Mapped[Decimal | None] = mapped_column(Numeric)
    filled_at: Mapped[datetime] = mapped_column(_TIME)
    in_ledger: Mapped[bool] = mapped_column(Boolean)
    """False while the ledger does not know it, also after a stop in the middle."""


class ReconciliationRow(Base):
    __tablename__ = "reconciliations"

    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("portfolio_accounts.id"), primary_key=True)
    at: Mapped[datetime] = mapped_column(_TIME, primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    """For two in the same moment."""
    findings: Mapped[list[dict[str, object]]] = mapped_column(JSONB)


def _values(order: SavedOrder) -> dict[str, object]:
    intent = order.intent
    return {
        "account_id": intent.account_id,
        "strategy_version_id": intent.strategy_version_id,
        "mode": intent.mode,
        "purpose": intent.purpose,
        "trace_id": intent.trace_id,
        "state": order.state,
        "version": order.version,
        "intent": _INTENT.dump_python(intent, mode="json"),
        "filled": [str(done) for done in order.filled],
        "entry_id": order.entry_id,
        "planned_loss": order.planned_loss,
        "broker_order_id": order.broker_order_id,
        "reason": order.reason[:500],
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "sent_at": order.sent_at,
        "missing_since": order.missing_since,
        "cancel_asked": order.cancel_asked,
        "cancel_told_at": order.cancel_told_at,
        "approved_by": order.approved_by,
        "seen": order.seen and _SEEN.dump_python(order.seen, mode="json"),
        "part": order.part and _PART.dump_python(order.part, mode="json"),
    }


def _order(row: OrderRow) -> SavedOrder:
    return SavedOrder(
        intent=_INTENT.validate_python(row.intent),
        state=OrderState(row.state),
        created_at=row.created_at,
        updated_at=row.updated_at,
        version=row.version,
        filled=tuple(Decimal(done) for done in row.filled),
        entry_id=row.entry_id,
        planned_loss=row.planned_loss,
        broker_order_id=row.broker_order_id,
        reason=row.reason,
        sent_at=row.sent_at,
        missing_since=row.missing_since,
        cancel_asked=row.cancel_asked,
        cancel_told_at=row.cancel_told_at,
        approved_by=row.approved_by,
        seen=_SEEN.validate_python(row.seen) if row.seen else None,
        part=_PART.validate_python(row.part) if row.part else None,
    )


def _fill(row: FillRow) -> Fill:
    return Fill(
        row.broker_fill_id,
        row.client_order_id,
        row.instrument_id,
        Side(row.side),
        row.quantity,
        row.price,
        row.fees,
        row.filled_at,
    )


def _event(row: OrderEventRow) -> OrderEvent:
    return OrderEvent(row.event_id, row.at, OrderState(row.state), row.from_broker, row.text)


def merged(old: Fill, new: Fill) -> Fill | None:
    """The same trade again. None if it says nothing new. The fees may come later than the trade."""
    if replace(old, fees=None, filled_at=new.filled_at) != replace(new, fees=None):
        raise RecordsDifferError(f"The trade {new.broker_fill_id} came again with other numbers.")
    if new.fees is None or new.fees == old.fees:
        return None
    if old.fees is not None:
        raise RecordsDifferError(f"The fees of the trade {new.broker_fill_id} came again with another value.")
    return replace(old, fees=new.fees)


def traded(order: SavedOrder, fills: Sequence[Fill]) -> tuple[Decimal, ...]:
    return tuple(
        sum((f.quantity for f in fills if f.instrument_id == leg.instrument_id), Decimal(0))
        for leg in order.intent.legs
    )


def _unsettled(orders: Sequence[SavedOrder], known: Sequence[Fill]) -> frozenset[str]:
    by_order: dict[str, list[Fill]] = {}
    for fill in known:
        by_order.setdefault(fill.client_order_id, []).append(fill)
    return frozenset(o.id for o in orders if traded(o, by_order.get(o.id, [])) != o.done)


def own_event(before: SavedOrder | None, order: SavedOrder) -> OrderEvent | None:
    """A line in the story if the state changed."""
    if before is not None and before.state is order.state:
        return None
    name = f"own/{order.id}/{order.version}"
    return OrderEvent(name, order.updated_at, order.state, from_broker=False, text=order.reason)


def broker_event(message: Message) -> OrderEvent:
    fill, text = message.fill, message.order.reason
    if fill is not None:
        text = f"{fill.side} {fill.quantity} at {fill.price}. {text}".strip()
    return OrderEvent(message.event_id, message.received_at, message.order.state, from_broker=True, text=text)


class SavedOrders:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def add(self, order: SavedOrder) -> SavedOrder:
        async with self._database.transaction() as session:
            statement = insert(OrderRow).values(client_order_id=order.id, **_values(order))
            added = await session.scalar(
                statement.on_conflict_do_nothing(index_elements=["client_order_id"]).returning(
                    OrderRow.client_order_id
                )
            )
            if added is not None:
                self._tell(session, order, own_event(None, order))
                return order
        found = await self.get(order.id)
        if found is None:
            raise OrderStateError("This order cannot be read.")
        return found

    async def get(self, client_order_id: str) -> SavedOrder | None:
        async with self._database.transaction() as session:
            row = await session.get(OrderRow, client_order_id)
            return _order(row) if row else None

    async def change(self, client_order_id: str, edit: Edit, message: Message | None = None) -> SavedOrder:
        async with self._database.transaction() as session:
            row = await session.get(OrderRow, client_order_id, with_for_update=True)
            if row is None:
                raise OrderStateError("This order does not exist.")
            before = _order(row)
            if message is not None and not await self._is_new(session, before, message):
                return before
            fills = [
                _fill(item)
                for item in await session.scalars(
                    select(FillRow).where(FillRow.client_order_id == client_order_id)
                )
            ]
            order = edit(before, traded(before, fills))
            if order == before:
                return before
            order = replace(order, version=before.version + 1)
            for name, value in _values(order).items():
                setattr(row, name, value)
            self._tell(session, order, own_event(before, order))
            return order

    async def _is_new(self, session: AsyncSession, order: SavedOrder, message: Message) -> bool:
        account_id, event = order.intent.account_id, broker_event(message)
        if await session.get(OrderEventRow, (account_id, event.event_id)) is not None:
            return False
        self._tell(session, order, event)
        fill = message.fill
        if fill is not None:
            row = await session.get(FillRow, (account_id, fill.broker_fill_id))
            if row is None:
                values = {name: getattr(fill, name) for name in Fill.__slots__}
                session.add(FillRow(account_id=account_id, in_ledger=False, **values))
            elif (better := merged(_fill(row), fill)) is not None:
                row.fees, row.in_ledger = better.fees, False
            await session.flush()
        return True

    @staticmethod
    def _tell(session: AsyncSession, order: SavedOrder, event: OrderEvent | None) -> None:
        if event is not None:
            session.add(
                OrderEventRow(
                    account_id=order.intent.account_id,
                    event_id=event.event_id,
                    client_order_id=order.id,
                    at=event.at,
                    state=event.state,
                    from_broker=event.from_broker,
                    text=event.text[:500],
                )
            )

    async def open(self, account_id: UUID) -> list[SavedOrder]:
        query = (
            select(OrderRow)
            .where(OrderRow.account_id == account_id, OrderRow.state.not_in(FINAL))
            .order_by(OrderRow.created_at, OrderRow.client_order_id)
        )
        async with self._database.transaction() as session:
            return [_order(row) for row in await session.scalars(query)]

    async def newest(self, account_id: UUID, limit: int) -> list[SavedOrder]:
        query = select(OrderRow).where(OrderRow.account_id == account_id)
        query = query.order_by(OrderRow.created_at.desc(), OrderRow.client_order_id).limit(limit)
        async with self._database.transaction() as session:
            return [_order(row) for row in await session.scalars(query)]

    async def of_strategy(self, account_id: UUID, version_id: UUID, limit: int) -> list[SavedOrder]:
        query = select(OrderRow).where(
            OrderRow.account_id == account_id, OrderRow.strategy_version_id == version_id
        )
        query = query.order_by(OrderRow.created_at.desc(), OrderRow.client_order_id).limit(limit)
        async with self._database.transaction() as session:
            return [_order(row) for row in await session.scalars(query)][::-1]

    async def fills(self, client_order_id: str) -> list[Fill]:
        query = select(FillRow).where(FillRow.client_order_id == client_order_id).order_by(FillRow.filled_at)
        async with self._database.transaction() as session:
            return [_fill(row) for row in await session.scalars(query)]

    async def story(self, client_order_id: str) -> list[OrderEvent]:
        query = select(OrderEventRow).where(OrderEventRow.client_order_id == client_order_id)
        async with self._database.transaction() as session:
            rows = await session.scalars(query.order_by(OrderEventRow.at, OrderEventRow.event_id))
            return [_event(row) for row in rows]

    async def sent_since(self, account_id: UUID, since: datetime) -> int:
        return await self._count(OrderRow.account_id == account_id, OrderRow.sent_at >= since)

    async def entries_since(
        self, account_id: UUID, strategy_version_id: UUID, since: datetime, besides: UUID | None = None
    ) -> int:
        entry = func.coalesce(cast(OrderRow.entry_id, String), OrderRow.client_order_id)
        query = select(func.count(entry.distinct())).where(
            OrderRow.account_id == account_id,
            OrderRow.strategy_version_id == strategy_version_id,
            OrderRow.purpose == Purpose.ENTRY,
            OrderRow.sent_at >= since,
            OrderRow.entry_id.is_distinct_from(besides) if besides else true(),
        )
        async with self._database.transaction() as session:
            return await session.scalar(query) or 0

    async def of_entry(self, account_id: UUID, entry_id: UUID) -> list[SavedOrder]:
        query = (
            select(OrderRow)
            .where(OrderRow.account_id == account_id, OrderRow.entry_id == entry_id)
            .order_by(OrderRow.created_at, OrderRow.client_order_id)
        )
        async with self._database.transaction() as session:
            return [_order(row) for row in await session.scalars(query)]

    async def _count(self, *conditions: object) -> int:
        query = select(func.count()).select_from(OrderRow).where(*conditions)  # type: ignore[arg-type]
        async with self._database.transaction() as session:
            return await session.scalar(query) or 0

    async def unsettled(self, account_id: UUID, since: datetime) -> frozenset[str]:
        query = select(OrderRow).where(OrderRow.account_id == account_id, OrderRow.updated_at >= since)
        async with self._database.transaction() as session:
            orders = [_order(row) for row in await session.scalars(query)]
            known = select(FillRow).where(
                FillRow.client_order_id.in_([order.id for order in orders if order.filled]), FillRow.in_ledger
            )
            return _unsettled(orders, [_fill(row) for row in await session.scalars(known)])

    async def not_in_ledger(self, account_id: UUID) -> list[tuple[SavedOrder, Fill]]:
        query = (
            select(FillRow, OrderRow)
            .join(OrderRow, OrderRow.client_order_id == FillRow.client_order_id)
            .where(FillRow.account_id == account_id, FillRow.in_ledger.is_(False))
            .order_by(FillRow.filled_at, FillRow.broker_fill_id)
        )
        async with self._database.transaction() as session:
            return [(_order(order), _fill(fill)) for fill, order in await session.execute(query)]

    async def in_ledger(self, account_id: UUID, fill: Fill) -> None:
        """Only if the fees did not change in the meantime."""
        async with self._database.transaction() as session:
            row = await session.get(FillRow, (account_id, fill.broker_fill_id), with_for_update=True)
            if row is not None and row.fees == fill.fees:
                row.in_ledger = True

    async def save_check(self, check: Check) -> None:
        async with self._database.transaction() as session:
            newest = select(func.coalesce(func.max(ReconciliationRow.number), 0) + 1)
            number = await session.scalar(newest.where(ReconciliationRow.account_id == check.account_id))
            findings = _FINDINGS.dump_python(check.findings, mode="json")
            session.add(
                ReconciliationRow(account_id=check.account_id, at=check.at, number=number, findings=findings)
            )

    async def last_check(self, account_id: UUID, *, clean: bool = False) -> Check | None:
        query = select(ReconciliationRow).where(ReconciliationRow.account_id == account_id)
        if clean:
            query = query.where(func.jsonb_array_length(ReconciliationRow.findings) == 0)
        query = query.order_by(ReconciliationRow.number.desc()).limit(1)
        async with self._database.transaction() as session:
            row = await session.scalar(query)
        if row is None:
            return None
        return Check(row.account_id, row.at, _FINDINGS.validate_python(row.findings))


class OrdersInMemory:
    """The same for a backtest."""

    def __init__(self) -> None:
        self._orders: dict[str, SavedOrder] = {}
        self._story: dict[str, dict[str, OrderEvent]] = {}
        self._fills: dict[tuple[UUID, str], Fill] = {}
        self._waiting: dict[tuple[UUID, str], None] = {}
        self._checks: list[Check] = []
        # So that a long test does not search all of its orders again and again.
        self._account: dict[UUID, list[str]] = {}
        self._open: dict[UUID, dict[str, None]] = {}
        self._of_order: dict[str, list[tuple[UUID, str]]] = {}
        self._settled: set[str] = set()
        """Ended, with every fill in the ledger. A change takes an order out of it."""

    async def add(self, order: SavedOrder) -> SavedOrder:
        if order.id not in self._orders:
            self._keep(order)
            self._account.setdefault(order.intent.account_id, []).append(order.id)
            self._story[order.id] = {}
            self._tell(order.id, own_event(None, order))
        return self._orders[order.id]

    def _keep(self, order: SavedOrder) -> None:
        self._orders[order.id] = order
        self._settled.discard(order.id)
        found = self._open.setdefault(order.intent.account_id, {})
        if order.is_open:
            found.setdefault(order.id)
        else:
            found.pop(order.id, None)

    def _tell(self, order_id: str, event: OrderEvent | None) -> None:
        if event is not None:
            self._story[order_id][event.event_id] = event

    async def get(self, client_order_id: str) -> SavedOrder | None:
        return self._orders.get(client_order_id)

    async def change(self, client_order_id: str, edit: Edit, message: Message | None = None) -> SavedOrder:
        before = self._orders.get(client_order_id)
        if before is None:
            raise OrderStateError("This order does not exist.")
        if message is not None and message.event_id in self._story[client_order_id]:
            return before
        fills = await self.fills(client_order_id)
        better: Fill | None = None
        if message is not None and message.fill is not None:
            old = self._fills.get((before.intent.account_id, message.fill.broker_fill_id))
            better = message.fill if old is None else merged(old, message.fill)
            fills += [message.fill] if old is None else []
        order = edit(before, traded(before, fills))
        # Nothing is kept if one of the steps above raised an error.
        if message is not None:
            self._tell(client_order_id, broker_event(message))
        if better is not None:
            key = (before.intent.account_id, better.broker_fill_id)
            if key not in self._fills:
                self._of_order.setdefault(client_order_id, []).append(key)
            self._fills[key] = better
            self._waiting[key] = None
            self._settled.discard(client_order_id)
        if order != before:
            order = replace(order, version=before.version + 1)
            self._keep(order)
            self._tell(client_order_id, own_event(before, order))
        return order

    def _of(self, account_id: UUID) -> list[SavedOrder]:
        return _in_order(self._orders[name] for name in self._account.get(account_id, ()))

    async def open(self, account_id: UUID) -> list[SavedOrder]:
        return _in_order(self._orders[name] for name in self._open.get(account_id, ()))

    async def newest(self, account_id: UUID, limit: int) -> list[SavedOrder]:
        return sorted(self._of(account_id), key=lambda o: o.created_at, reverse=True)[:limit]

    async def of_strategy(self, account_id: UUID, version_id: UUID, limit: int) -> list[SavedOrder]:
        mine = [
            order
            for order in self._orders.values()
            if (order.intent.account_id, order.intent.strategy_version_id) == (account_id, version_id)
        ]
        return mine[-limit:]

    async def fills(self, client_order_id: str) -> list[Fill]:
        return [self._fills[key] for key in self._of_order.get(client_order_id, ())]

    async def story(self, client_order_id: str) -> list[OrderEvent]:
        found = self._story.get(client_order_id, {}).values()
        return sorted(found, key=lambda event: (event.at, event.event_id))

    async def sent_since(self, account_id: UUID, since: datetime) -> int:
        return sum(1 for order in self._of(account_id) if order.sent_at and order.sent_at >= since)

    async def entries_since(
        self, account_id: UUID, strategy_version_id: UUID, since: datetime, besides: UUID | None = None
    ) -> int:
        found = {
            order.entry_id or order.id
            for order in self._of(account_id)
            if order.sent_at
            and order.sent_at >= since
            and order.intent.purpose == Purpose.ENTRY
            and order.intent.strategy_version_id == strategy_version_id
        }
        return len(found - {besides})

    async def of_entry(self, account_id: UUID, entry_id: UUID) -> list[SavedOrder]:
        return [order for order in self._of(account_id) if order.entry_id == entry_id]

    async def unsettled(self, account_id: UUID, since: datetime) -> frozenset[str]:
        found = set()
        for name in self._account.get(account_id, ()):
            order = self._orders[name]
            if name in self._settled or order.updated_at < since:
                continue
            keys = self._of_order.get(name, ())
            if _unsettled([order], [self._fills[key] for key in keys if key not in self._waiting]):
                found.add(name)
            elif not order.is_open:
                self._settled.add(name)
        return frozenset(found)

    async def not_in_ledger(self, account_id: UUID) -> list[tuple[SavedOrder, Fill]]:
        found = [self._fills[key] for key in self._waiting if key[0] == account_id]
        found.sort(key=lambda fill: (fill.filled_at, fill.broker_fill_id))
        return [(self._orders[fill.client_order_id], fill) for fill in found]

    async def in_ledger(self, account_id: UUID, fill: Fill) -> None:
        self._waiting.pop((account_id, fill.broker_fill_id), None)

    async def save_check(self, check: Check) -> None:
        self._checks.append(check)

    async def last_check(self, account_id: UUID, *, clean: bool = False) -> Check | None:
        mine = (check for check in reversed(self._checks) if check.account_id == account_id)
        return next((check for check in mine if check.is_clean or not clean), None)


def _in_order(orders: Iterable[SavedOrder]) -> list[SavedOrder]:
    return sorted(orders, key=lambda order: (order.created_at, order.id))
