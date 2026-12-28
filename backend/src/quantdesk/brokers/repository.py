"""Which broker belongs to which account. Its login is kept encrypted by `access`."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Uuid, delete, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.brokers.models import BrokerName, Connection
from quantdesk.core.database import Base
from quantdesk.core.domain import Mode


class BrokerAccountRow(Base):
    __tablename__ = "broker_accounts"
    __table_args__ = (CheckConstraint("mode = 'paper'", name="only_paper"),)

    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("portfolio_accounts.id"), primary_key=True)
    broker: Mapped[str] = mapped_column(String(20))
    mode: Mapped[str] = mapped_column(String(10))
    connected_by: Mapped[UUID] = mapped_column(Uuid)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    capabilities: Mapped[dict[str, object]] = mapped_column(JSONB)
    locked: Mapped[bool] = mapped_column(Boolean)


def _connection(row: BrokerAccountRow) -> Connection:
    return Connection(
        row.account_id,
        BrokerName(row.broker),
        Mode(row.mode),
        row.connected_by,
        row.connected_at,
        row.capabilities,
        row.locked,
    )


class BrokerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, item: Connection) -> None:
        values = {
            "broker": item.broker,
            "mode": item.mode,
            "connected_by": item.connected_by,
            "connected_at": item.connected_at,
            "capabilities": dict(item.capabilities),
            "locked": item.locked,
        }
        statement = insert(BrokerAccountRow).values(account_id=item.account_id, **values)
        await self._session.execute(
            statement.on_conflict_do_update(index_elements=["account_id"], set_=values)
        )

    async def get(self, account_id: UUID) -> Connection | None:
        row = await self._session.get(BrokerAccountRow, account_id)
        return _connection(row) if row else None

    async def all(self) -> list[Connection]:
        rows = await self._session.scalars(select(BrokerAccountRow).order_by(BrokerAccountRow.connected_at))
        return [_connection(row) for row in rows]

    async def lock(self, account_id: UUID) -> None:
        await self._session.execute(
            update(BrokerAccountRow).where(BrokerAccountRow.account_id == account_id).values(locked=True)
        )

    async def remove(self, account_id: UUID) -> None:
        await self._session.execute(delete(BrokerAccountRow).where(BrokerAccountRow.account_id == account_id))
