"""Saved scans. The application may add and read them, never change them."""

import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, Uuid, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.domain import Timeframe
from quantdesk.parameters.models import Space
from quantdesk.scanner.conditions import operand_to_json, parse, parse_operand, to_json
from quantdesk.scanner.models import Scan, ScanDraft


class ScanRow(Base):
    __tablename__ = "scans"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    condition: Mapped[str] = mapped_column(Text)
    choices: Mapped[str] = mapped_column(Text)
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("name", "version"),)


def _choices(draft: ScanDraft) -> str:
    return json.dumps(
        {
            "rank_by": None if draft.rank_by is None else operand_to_json(draft.rank_by),
            "highest_first": draft.highest_first,
            "instrument_ids": [str(item) for item in draft.instrument_ids],
            "timeframe": draft.timeframe,
            "source": draft.source,
            "prices": draft.prices,
            "definitions": draft.space.to_json(),
            "values": draft.space.values_to_json(draft.values),
        },
        sort_keys=True,
    )


def _to_scan(row: ScanRow) -> Scan:
    choices = json.loads(row.choices)
    space = Space.from_json(choices["definitions"])
    rank = choices["rank_by"]
    draft = ScanDraft(
        name=row.name,
        condition=parse(json.loads(row.condition)),
        rank_by=None if rank is None else parse_operand(rank),
        highest_first=choices["highest_first"],
        instrument_ids=tuple(UUID(item) for item in choices["instrument_ids"]),
        timeframe=Timeframe(choices["timeframe"]),
        source=choices["source"],
        prices=choices["prices"],
        space=space,
        values=space.values_from_json(choices["values"]),
    )
    return Scan(row.id, row.version, draft, row.condition, row.created_by, row.created_at)


class ScanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, name: str) -> None:
        key = func.hashtextextended(f"scans/{name}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, scan_id: UUID, version: int, draft: ScanDraft, by: UUID, at: datetime) -> Scan:
        row = ScanRow(
            id=scan_id,
            name=draft.name,
            version=version,
            condition=json.dumps(to_json(draft.condition), sort_keys=True),
            choices=_choices(draft),
            created_by=by,
            created_at=at,
        )
        self._session.add(row)
        await self._session.flush()
        return _to_scan(row)

    async def newest(self, name: str) -> Scan | None:
        query = select(ScanRow).where(ScanRow.name == name).order_by(ScanRow.version.desc()).limit(1)
        row = await self._session.scalar(query)
        return _to_scan(row) if row else None

    async def all(self) -> list[Scan]:
        """The newest version of each scan, by name."""
        query = select(ScanRow).ext(distinct_on(ScanRow.name)).order_by(ScanRow.name, ScanRow.version.desc())
        return [_to_scan(row) for row in await self._session.scalars(query)]

    async def get(self, scan_id: UUID) -> Scan | None:
        row = await self._session.get(ScanRow, scan_id)
        return _to_scan(row) if row else None
