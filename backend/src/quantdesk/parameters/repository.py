"""Parameter sets. The application may add and read them, never change them."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, String, Text, UniqueConstraint, Uuid, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.parameters.models import ParameterSet, Space


class ParameterSetRow(Base):
    __tablename__ = "parameter_sets"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    strategy_version_id: Mapped[UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    definitions: Mapped[str] = mapped_column(Text)
    chosen: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("strategy_version_id", "name", "version"),)


def to_row(item: ParameterSet) -> ParameterSetRow:
    return ParameterSetRow(
        id=item.id,
        strategy_version_id=item.strategy_version_id,
        name=item.name,
        version=item.version,
        definitions=item.space.to_json(),
        chosen=item.space.values_to_json(item.values),
        created_by=item.created_by,
        created_at=item.created_at,
    )


def to_set(row: ParameterSetRow) -> ParameterSet:
    space = Space.from_json(row.definitions)
    values = space.values_from_json(row.chosen)
    return ParameterSet(
        row.id, row.strategy_version_id, row.name, row.version, space, values, row.created_by, row.created_at
    )


class ParameterRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, strategy_version_id: UUID, name: str) -> None:
        key = func.hashtextextended(f"parameters/{strategy_version_id}/{name}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, item: ParameterSet) -> None:
        self._session.add(to_row(item))
        await self._session.flush()

    async def get(self, set_id: UUID) -> ParameterSet | None:
        row = await self._session.get(ParameterSetRow, set_id)
        return to_set(row) if row else None

    async def versions(self, strategy_version_id: UUID, name: str) -> list[ParameterSet]:
        """Newest first."""
        query = select(ParameterSetRow).where(
            ParameterSetRow.strategy_version_id == strategy_version_id, ParameterSetRow.name == name
        )
        rows = await self._session.scalars(query.order_by(ParameterSetRow.version.desc()))
        return [to_set(row) for row in rows]

    async def newest(self, strategy_version_id: UUID) -> list[ParameterSet]:
        query = (
            select(ParameterSetRow)
            .ext(distinct_on(ParameterSetRow.name))
            .where(ParameterSetRow.strategy_version_id == strategy_version_id)
            .order_by(ParameterSetRow.name, ParameterSetRow.version.desc())
        )
        return [to_set(row) for row in await self._session.scalars(query)]
