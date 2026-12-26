"""Settings tables. History rows can be added but never changed: the database refuses it."""

import json
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Identity, Index, String, Text, Uuid, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.settings.models import SettingChange, SettingValue


class SettingRow(Base):
    __tablename__ = "settings"

    owner: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class SettingChangeRow(Base):
    __tablename__ = "setting_changes"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner: Mapped[str] = mapped_column(String(36))
    key: Mapped[str] = mapped_column(String(100))
    changed_by: Mapped[UUID] = mapped_column(Uuid)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    old_value: Mapped[str] = mapped_column(Text)
    new_value: Mapped[str] = mapped_column(Text)

    __table_args__ = (Index("ix_setting_changes_owner", "owner", "key", "id"),)


class SettingsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, owner: str, key: str) -> None:
        """Until the transaction ends, nobody else can change this setting."""
        await self._session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"{owner}/{key}", 0)))
        )

    async def values(self, owners: Sequence[str]) -> dict[str, SettingValue]:
        rows = await self._session.scalars(select(SettingRow).where(SettingRow.owner.in_(owners)))
        return {row.key: json.loads(row.value) for row in rows}

    async def save(self, owner: str, change: SettingChange) -> None:
        new = json.dumps(change.new_value)
        statement = insert(SettingRow).values(owner=owner, key=change.key, value=new)
        await self._session.execute(
            statement.on_conflict_do_update(index_elements=["owner", "key"], set_={"value": new})
        )
        self._session.add(
            SettingChangeRow(
                owner=owner,
                key=change.key,
                changed_by=change.changed_by,
                changed_at=change.changed_at,
                old_value=json.dumps(change.old_value),
                new_value=new,
            )
        )

    async def history(self, owner: str, key: str, limit: int) -> list[SettingChange]:
        query = select(SettingChangeRow).where(SettingChangeRow.owner == owner, SettingChangeRow.key == key)
        rows = await self._session.scalars(query.order_by(SettingChangeRow.id.desc()).limit(limit))
        return [
            SettingChange(
                row.key, row.changed_by, row.changed_at, json.loads(row.old_value), json.loads(row.new_value)
            )
            for row in rows
        ]
