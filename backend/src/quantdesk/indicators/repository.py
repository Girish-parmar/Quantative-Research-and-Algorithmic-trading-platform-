"""Custom indicators. The application may add and read them, never change them."""

import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, Uuid, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.indicators.models import CustomIndicator, CustomKind, Draft
from quantdesk.parameters.models import Space


class CustomIndicatorRow(Base):
    __tablename__ = "custom_indicators"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    definitions: Mapped[str] = mapped_column(Text)
    outputs: Mapped[str] = mapped_column(Text)
    warmup_bars: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("name", "version"),)


def _to_row(item: CustomIndicator) -> CustomIndicatorRow:
    draft = item.draft
    return CustomIndicatorRow(
        id=item.id,
        name=draft.name,
        version=item.version,
        kind=draft.kind.value,
        text=draft.text,
        definitions=draft.space.to_json(),
        outputs=json.dumps(draft.outputs),
        warmup_bars=draft.warmup_bars,
        created_by=item.created_by,
        created_at=item.created_at,
    )


def _to_item(row: CustomIndicatorRow) -> CustomIndicator:
    space, outputs = Space.from_json(row.definitions), tuple(json.loads(row.outputs))
    draft = Draft(row.name, CustomKind(row.kind), row.text, space, outputs, row.warmup_bars)
    return CustomIndicator(row.id, row.version, draft, row.created_by, row.created_at)


class CustomIndicatorRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, name: str) -> None:
        key = func.hashtextextended(f"custom_indicators/{name}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, item: CustomIndicator) -> None:
        self._session.add(_to_row(item))
        await self._session.flush()

    async def find(self, name: str, version: int | None = None) -> CustomIndicator | None:
        """The newest version, unless one is named."""
        query = select(CustomIndicatorRow).where(CustomIndicatorRow.name == name)
        if version is not None:
            query = query.where(CustomIndicatorRow.version == version)
        row = await self._session.scalar(query.order_by(CustomIndicatorRow.version.desc()).limit(1))
        return _to_item(row) if row else None

    async def newest(self) -> list[CustomIndicator]:
        query = select(CustomIndicatorRow).ext(distinct_on(CustomIndicatorRow.name))
        rows = await self._session.scalars(
            query.order_by(CustomIndicatorRow.name, CustomIndicatorRow.version.desc())
        )
        return [_to_item(row) for row in rows]
