"""Market events table. Versions are only added, never changed."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Text, UniqueConstraint, Uuid, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column

from quantdesk.core.database import Base
from quantdesk.market_events.models import RESTRICTIONS, EventKind, MarketEvent, NewEvent


class MarketEventRow(Base):
    __tablename__ = "market_events"
    __table_args__ = (UniqueConstraint("key", "version"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    key: Mapped[UUID] = mapped_column(Uuid)
    version: Mapped[int]
    kind: Mapped[str] = mapped_column(Text)
    instrument_id: Mapped[UUID | None] = mapped_column(ForeignKey("instruments.id"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    cancelled: Mapped[bool]
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_by: Mapped[UUID | None] = mapped_column(Uuid)


_SHARED = ("kind", "instrument_id", "starts_at", "ends_at", "available_at", "source", "title")


def _to_event(row: MarketEventRow) -> MarketEvent:
    values: dict[str, Any] = {name: getattr(row, name) for name in _SHARED}
    values["kind"] = EventKind(row.kind)
    return MarketEvent(
        **values, key=row.key, version=row.version, cancelled=row.cancelled, recorded_at=row.recorded_at
    )


class EventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self, event: NewEvent, *, key: UUID, version: int, cancelled: bool, at: datetime, by: UUID | None
    ) -> MarketEvent:
        values = {name: getattr(event, name) for name in _SHARED}
        row = MarketEventRow(
            id=uuid4(),
            key=key,
            version=version,
            cancelled=cancelled,
            recorded_at=at,
            recorded_by=by,
            **values,
        )
        self._session.add(row)
        await self._session.flush()
        return _to_event(row)

    async def latest(self, key: UUID) -> MarketEvent | None:
        newest = (
            select(MarketEventRow).where(MarketEventRow.key == key).order_by(MarketEventRow.version.desc())
        )
        row = await self._session.scalar(newest.limit(1))
        return _to_event(row) if row else None

    async def versions(self, instrument_id: UUID, kind: EventKind, until: datetime) -> list[MarketEvent]:
        """Every version that was known by then, from old to new."""
        query = select(MarketEventRow).where(
            MarketEventRow.instrument_id == instrument_id,
            MarketEventRow.kind == kind,
            MarketEventRow.available_at <= until,
        )
        rows = await self._session.scalars(query.order_by(MarketEventRow.key, MarketEventRow.version))
        return [_to_event(row) for row in rows]

    async def known(
        self, instrument_ids: Sequence[UUID | None], start: datetime, end: datetime, as_of: datetime
    ) -> list[MarketEvent]:
        """The newest version known at that time, if it touches the period and was not cancelled."""
        own = MarketEventRow.instrument_id.in_([item for item in instrument_ids if item])
        whole_market = MarketEventRow.instrument_id.is_(None)
        versions = (
            select(MarketEventRow)
            .ext(distinct_on(MarketEventRow.key))
            .where(MarketEventRow.available_at <= as_of, or_(own, whole_market))
            .order_by(MarketEventRow.key, MarketEventRow.version.desc())
        )
        row = aliased(MarketEventRow, versions.subquery())
        still_active = row.ends_at.is_(None) & row.kind.in_(RESTRICTIONS)
        touches = or_(row.starts_at >= start, row.ends_at > start, still_active)
        query = select(row).where(row.cancelled.is_(False), row.starts_at <= end, touches)
        return [
            _to_event(item) for item in await self._session.scalars(query.order_by(row.starts_at, row.key))
        ]
