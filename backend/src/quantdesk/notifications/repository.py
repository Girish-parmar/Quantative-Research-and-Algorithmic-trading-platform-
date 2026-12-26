"""Alert tables."""

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    Uuid,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.notifications.models import Alert, Delivery, Severity


class AlertRow(Base):
    __tablename__ = "alerts"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    severity: Mapped[str] = mapped_column(String(10))
    code: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(String(26))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When to send it next. Empty means finished."""
    attempts: Mapped[int]

    __table_args__ = (
        Index("ix_alerts_user_id", "user_id", "created_at"),
        Index("ix_alerts_due", "due_at", postgresql_where=text("due_at IS NOT NULL")),
    )


class DeliveryRow(Base):
    __tablename__ = "alert_deliveries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    alert_id: Mapped[UUID] = mapped_column(ForeignKey("alerts.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(200))


def to_alert(row: AlertRow) -> Alert:
    return Alert(
        id=row.id,
        user_id=row.user_id,
        severity=Severity(row.severity),
        code=row.code,
        title=row.title,
        body=row.body,
        trace_id=row.trace_id,
        created_at=row.created_at,
        accepted_at=row.accepted_at,
    )


class AlertRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, alert: Alert, due_at: datetime) -> None:
        self._session.add(
            AlertRow(
                id=alert.id,
                user_id=alert.user_id,
                severity=alert.severity,
                code=alert.code,
                title=alert.title,
                body=alert.body,
                trace_id=alert.trace_id,
                created_at=alert.created_at,
                due_at=due_at,
                attempts=0,
            )
        )
        await self._session.flush()

    async def claim_due(self, now: datetime, until: datetime, limit: int) -> list[tuple[Alert, int]]:
        """Take the alerts to send now. If this process stops, they are due again at `until`."""
        query = (
            select(AlertRow)
            .where(AlertRow.due_at <= now)
            .order_by(AlertRow.due_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = (await self._session.scalars(query)).all()
        for row in rows:
            row.due_at = until
            row.attempts += 1
        return [(to_alert(row), row.attempts) for row in rows]

    async def reschedule(self, alert_id: UUID, due_at: datetime | None) -> None:
        """An alert that was accepted meanwhile stays finished."""
        statement = update(AlertRow).where(AlertRow.id == alert_id, AlertRow.accepted_at.is_(None))
        await self._session.execute(statement.values(due_at=due_at))

    async def add_deliveries(self, items: Iterable[Delivery]) -> None:
        self._session.add_all(
            DeliveryRow(alert_id=d.alert_id, channel=d.channel, at=d.at, error=d.error) for d in items
        )
        await self._session.flush()

    async def deliveries(self, limit: int) -> list[Delivery]:
        """The newest ones, oldest first."""
        rows = await self._session.scalars(select(DeliveryRow).order_by(DeliveryRow.id.desc()).limit(limit))
        return [Delivery(row.alert_id, row.channel, row.at, row.error) for row in reversed(rows.all())]

    async def inbox(self, user_id: UUID, *, open_only: bool, limit: int) -> list[Alert]:
        query = select(AlertRow).where(AlertRow.user_id == user_id)
        if open_only:
            query = query.where(AlertRow.accepted_at.is_(None))
        rows = await self._session.scalars(
            query.order_by(AlertRow.created_at.desc(), AlertRow.id).limit(limit)
        )
        return [to_alert(row) for row in rows]

    async def accept(self, alert_id: UUID, user_id: UUID, now: datetime) -> bool:
        """The first time counts. False if this person has no such alert."""
        row = await self._session.get(AlertRow, alert_id, with_for_update=True)
        if row is None or row.user_id != user_id:
            return False
        row.accepted_at = row.accepted_at or now
        row.due_at = None
        return True
