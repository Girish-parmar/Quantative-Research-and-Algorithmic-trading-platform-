"""Saved lists of features. The application may add and read them, never change them."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, Uuid, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.features.models import FeatureKind, FeatureSet, FeatureSpec


class FeatureSetRow(Base):
    __tablename__ = "feature_sets"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    specs: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("name", "version"),)


def _to_json(specs: tuple[FeatureSpec, ...]) -> str:
    fields = FeatureSpec.__dataclass_fields__
    plain = [{name: getattr(spec, name) for name in fields} for spec in specs]
    return json.dumps([item | {"parameters": dict(item["parameters"])} for item in plain], sort_keys=True)


def _from_json(text: str) -> tuple[FeatureSpec, ...]:
    def spec(item: dict[str, Any]) -> FeatureSpec:
        kind = FeatureKind(item.pop("kind"))
        return FeatureSpec(kind=kind, **item)

    return tuple(spec(item) for item in json.loads(text))


def _to_set(row: FeatureSetRow) -> FeatureSet:
    return FeatureSet(row.id, row.name, row.version, _from_json(row.specs), row.created_by, row.created_at)


class FeatureSetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, name: str) -> None:
        key = func.hashtextextended(f"feature_sets/{name}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, item: FeatureSet) -> None:
        self._session.add(
            FeatureSetRow(
                id=item.id,
                name=item.name,
                version=item.version,
                specs=_to_json(item.specs),
                created_by=item.created_by,
                created_at=item.created_at,
            )
        )
        await self._session.flush()

    async def get(self, set_id: UUID) -> FeatureSet | None:
        row = await self._session.get(FeatureSetRow, set_id)
        return _to_set(row) if row else None

    async def newest(self, name: str) -> FeatureSet | None:
        query = select(FeatureSetRow).where(FeatureSetRow.name == name)
        row = await self._session.scalar(query.order_by(FeatureSetRow.version.desc()).limit(1))
        return _to_set(row) if row else None
