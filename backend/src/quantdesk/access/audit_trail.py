"""Append-only record of sensitive actions. The database refuses a change or a deletion."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Identity, String, Uuid, select
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.access.models import AuditEvent
from quantdesk.core.clock import Clock
from quantdesk.core.database import Base, Database
from quantdesk.core.logging import clean_text, current_trace_id


class AuditRow(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(50))
    trace_id: Mapped[str | None] = mapped_column(String(26))
    address: Mapped[str | None] = mapped_column(String(50))


class AuditTrail:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._database = database
        self._clock = clock

    async def record(self, action: str, outcome: str, *, user_id: UUID | None, address: str | None) -> None:
        """Say what was done, never the values that were sent."""
        row = AuditRow(
            at=self._clock.now(),
            user_id=user_id,
            action=clean_text(action)[:200],
            outcome=outcome[:50],
            trace_id=current_trace_id(),
            address=address and address[:50],
        )
        async with self._database.transaction() as session:
            session.add(row)

    async def latest(self, limit: int = 100) -> list[AuditEvent]:
        async with self._database.transaction() as session:
            rows = await session.scalars(select(AuditRow).order_by(AuditRow.id.desc()).limit(limit))
            return [AuditEvent(r.at, r.user_id, r.action, r.outcome, r.trace_id, r.address) for r in rows]
