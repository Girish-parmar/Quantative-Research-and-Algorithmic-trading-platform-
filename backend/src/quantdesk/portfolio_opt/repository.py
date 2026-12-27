"""Plans in the database. They are never changed or deleted."""

from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import DateTime, Text, UniqueConstraint, Uuid, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base, Database
from quantdesk.portfolio_opt.models import Plan

_PLAN = TypeAdapter(Plan)


class PlanRow(Base):
    __tablename__ = "portfolio_plans"
    __table_args__ = (UniqueConstraint("asked_by", "request_key"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    plan: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str] = mapped_column(Text)
    asked_by: Mapped[UUID] = mapped_column(Uuid)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SavedPlans:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def find(self, by: UUID, key: str) -> Plan | None:
        query = select(PlanRow.plan).where(PlanRow.asked_by == by, PlanRow.request_key == key)
        async with self._database.transaction() as session:
            found = await session.scalar(query)
        return None if found is None else _PLAN.validate_json(found)

    async def add(self, item: Plan, key: str) -> Plan:
        """The same key of the same person gives the plan that is already there."""
        values = {
            "id": item.id, "plan": _PLAN.dump_json(item).decode(), "request_key": key,
            "asked_by": item.asked_by, "asked_at": item.asked_at,
        }  # fmt: skip
        async with self._database.transaction() as session:
            await session.execute(insert(PlanRow).values(values).on_conflict_do_nothing())
        return await self.find(item.asked_by, key) or item

    async def get(self, plan_id: UUID) -> Plan | None:
        async with self._database.transaction() as session:
            row = await session.get(PlanRow, plan_id)
        return _PLAN.validate_json(row.plan) if row else None

    async def newest(self, limit: int) -> list[Plan]:
        query = select(PlanRow.plan).order_by(PlanRow.asked_at.desc(), PlanRow.id).limit(limit)
        async with self._database.transaction() as session:
            return [_PLAN.validate_json(text) for text in await session.scalars(query)]
