"""The saved ledger. The application may add to it, never change it. Only `positions` is a copy.

The database itself also refuses a change whose two sides are not equal.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    delete,
    func,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.domain import Mode
from quantdesk.core.ids import new_id
from quantdesk.portfolio.models import (
    Account,
    Book,
    Details,
    Entry,
    Holder,
    Kind,
    Lot,
    Saved,
    SavedValue,
    Transaction,
)

_NO_STRATEGY = UUID(int=0)
"""In the key of a table a missing value is not allowed."""


class AccountRow(Base):
    __tablename__ = "portfolio_accounts"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    mode: Mapped[str] = mapped_column(String(10))
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TransactionRow(Base):
    __tablename__ = "ledger_transactions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("portfolio_accounts.id"))
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str] = mapped_column(String(200))
    same: Mapped[str] = mapped_column(String(500))
    """What was asked for. A repeat with the same reference must ask for the same."""
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trace_id: Mapped[str] = mapped_column(String(26), index=True)
    strategy_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    entry_id: Mapped[UUID | None] = mapped_column(Uuid)
    purpose: Mapped[str] = mapped_column(String(40))
    order_id: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[UUID | None] = mapped_column(Uuid)
    instrument_id: Mapped[UUID | None] = mapped_column(ForeignKey("instruments.id"))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric)
    price: Mapped[Decimal | None] = mapped_column(Numeric)
    fees_known: Mapped[bool] = mapped_column(Boolean)

    __table_args__ = (UniqueConstraint("account_id", "number"), UniqueConstraint("reference", "account_id"))


class EntryRow(Base):
    __tablename__ = "ledger_entries"

    transaction_id: Mapped[UUID] = mapped_column(ForeignKey("ledger_transactions.id"), primary_key=True)
    place: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    book: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal] = mapped_column(Numeric)
    currency: Mapped[str] = mapped_column(String(3))
    instrument_id: Mapped[UUID | None] = mapped_column(ForeignKey("instruments.id"))
    strategy_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    quantity: Mapped[Decimal] = mapped_column(Numeric)


class PositionRow(Base):
    __tablename__ = "positions"

    account_id: Mapped[UUID] = mapped_column(ForeignKey("portfolio_accounts.id"), primary_key=True)
    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    strategy_version_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric)
    cost: Mapped[Decimal] = mapped_column(Numeric)


class ValueRow(Base):
    __tablename__ = "account_values"

    account_id: Mapped[UUID] = mapped_column(ForeignKey("portfolio_accounts.id"), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    equity: Mapped[Decimal] = mapped_column(Numeric)
    cash: Mapped[Decimal] = mapped_column(Numeric)
    deposits: Mapped[Decimal] = mapped_column(Numeric)


class PortfolioRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, account_id: UUID) -> None:
        """One change of an account at a time, so two fills cannot use the same old position."""
        key = func.hashtextextended(f"portfolio/{account_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    # ---- accounts ----

    async def add_account(self, item: Account, by: UUID) -> None:
        self._session.add(
            AccountRow(id=item.id, name=item.name, mode=item.mode, created_by=by, created_at=item.created_at)
        )
        await self._session.flush()

    async def account(self, account_id: UUID) -> Account | None:
        row = await self._session.get(AccountRow, account_id)
        return _to_account(row) if row else None

    async def accounts(self) -> list[Account]:
        rows = await self._session.scalars(select(AccountRow).order_by(AccountRow.name))
        return [_to_account(row) for row in rows]

    # ---- the ledger ----

    async def find(self, account_id: UUID, reference: str) -> tuple[Saved, str] | None:
        row = await self._session.scalar(
            select(TransactionRow).where(
                TransactionRow.account_id == account_id, TransactionRow.reference == reference
            )
        )
        return ((await self._saved([row]))[0], row.same) if row else None

    async def add(self, account_id: UUID, change: Transaction, same: str, at: datetime) -> Saved:
        """The account must be locked."""
        newest = await self._session.scalar(
            select(func.max(TransactionRow.number)).where(TransactionRow.account_id == account_id)
        )
        saved, details = Saved(new_id(), account_id, (newest or 0) + 1, at, change), change.details
        self._session.add(
            TransactionRow(
                id=saved.id,
                account_id=account_id,
                number=saved.number,
                kind=change.kind,
                reference=details.reference,
                same=same,
                at=details.at,
                recorded_at=at,
                trace_id=details.trace_id,
                strategy_version_id=details.strategy_version_id,
                entry_id=details.entry_id,
                purpose=details.purpose,
                order_id=details.order_id,
                reason=details.reason,
                recorded_by=details.recorded_by,
                instrument_id=change.instrument_id,
                quantity=change.quantity,
                price=change.price,
                fees_known=change.fees_known,
            )
        )
        await self._session.flush()
        self._session.add_all(
            EntryRow(
                transaction_id=saved.id,
                place=place,
                book=entry.book,
                amount=entry.amount,
                currency=entry.currency,
                instrument_id=entry.holder.instrument_id if entry.holder else None,
                strategy_version_id=entry.holder.strategy_version_id if entry.holder else None,
                quantity=entry.quantity,
            )
            for place, entry in enumerate(change.entries)
        )
        await self._session.flush()
        return saved

    async def history(self, account_id: UUID, *, newest: int | None = None) -> list[Saved]:
        """In the order in which it was recorded."""
        query = select(TransactionRow).where(TransactionRow.account_id == account_id)
        query = query.order_by(TransactionRow.number.desc()).limit(newest)
        return await self._saved(list(await self._session.scalars(query))[::-1])

    async def _saved(self, rows: Sequence[TransactionRow]) -> list[Saved]:
        entries: dict[UUID, list[Entry]] = defaultdict(list)
        query = select(EntryRow).where(EntryRow.transaction_id.in_([row.id for row in rows]))
        for row in await self._session.scalars(query.order_by(EntryRow.transaction_id, EntryRow.place)):
            entries[row.transaction_id].append(_to_entry(row))
        return [_to_saved(row, tuple(entries[row.id])) for row in rows]

    async def totals(self, account_id: UUID) -> dict[Book, Decimal]:
        query = (
            select(EntryRow.book, func.sum(EntryRow.amount))
            .join(TransactionRow)
            .where(TransactionRow.account_id == account_id)
            .group_by(EntryRow.book)
        )
        found = {Book(book): total for book, total in await self._session.execute(query)}
        return {book: found.get(book, Decimal(0)) for book in Book}

    async def fills_without_fees(self, account_id: UUID) -> int:
        """A fee that came later has the reference of its fill."""
        query = select(TransactionRow.kind, TransactionRow.reference).where(
            TransactionRow.account_id == account_id,
            (TransactionRow.kind == Kind.FEE) | ~TransactionRow.fees_known,
        )
        rows = [(kind, reference) for kind, reference in await self._session.execute(query)]
        later = {reference for kind, reference in rows if kind == Kind.FEE}
        return sum(kind == Kind.FILL and f"fee/{reference}" not in later for kind, reference in rows)

    # ---- positions, a copy of the ledger ----

    async def lots(self, account_id: UUID) -> dict[Holder, Lot]:
        rows = await self._session.scalars(select(PositionRow).where(PositionRow.account_id == account_id))
        return {
            Holder(
                row.instrument_id,
                None if row.strategy_version_id == _NO_STRATEGY else row.strategy_version_id,
            ): Lot(row.quantity, row.cost)
            for row in rows
        }

    async def replace_lots(
        self, account_id: UUID, old: Mapping[Holder, Lot], new: Mapping[Holder, Lot]
    ) -> None:
        for holder in sorted(old.keys() | new.keys(), key=str):
            before, now = old.get(holder), new.get(holder)
            if before == now:
                continue
            key = {
                "account_id": account_id,
                "instrument_id": holder.instrument_id,
                "strategy_version_id": holder.strategy_version_id or _NO_STRATEGY,
            }
            if now is None:
                await self._session.execute(delete(PositionRow).filter_by(**key))
            else:
                await self._session.merge(PositionRow(**key, quantity=now.quantity, cost=now.cost))
        await self._session.flush()

    # ---- values over time ----

    async def add_value(self, item: SavedValue) -> None:
        if await self._session.get(ValueRow, (item.account_id, item.at)) is None:
            self._session.add(
                ValueRow(
                    account_id=item.account_id,
                    at=item.at,
                    equity=item.equity,
                    cash=item.cash,
                    deposits=item.deposits,
                )
            )

    async def values(self, account_id: UUID) -> list[SavedValue]:
        query = select(ValueRow).where(ValueRow.account_id == account_id).order_by(ValueRow.at)
        return [
            SavedValue(row.account_id, row.at, row.equity, row.cash, row.deposits)
            for row in await self._session.scalars(query)
        ]


def _to_account(row: AccountRow) -> Account:
    return Account(row.id, row.name, Mode(row.mode), row.created_at)


def _to_entry(row: EntryRow) -> Entry:
    holder = Holder(row.instrument_id, row.strategy_version_id) if row.instrument_id else None
    return Entry(Book(row.book), row.amount, row.currency, holder, row.quantity)


def _to_saved(row: TransactionRow, entries: tuple[Entry, ...]) -> Saved:
    details = Details(
        at=row.at,
        reference=row.reference,
        trace_id=row.trace_id,
        strategy_version_id=row.strategy_version_id,
        entry_id=row.entry_id,
        purpose=row.purpose,
        order_id=row.order_id,
        reason=row.reason,
        recorded_by=row.recorded_by,
    )
    change = Transaction(
        Kind(row.kind), details, entries, row.instrument_id, row.quantity, row.price, row.fees_known
    )
    return Saved(row.id, row.account_id, row.number, row.recorded_at, change)
