"""Open interest of each contract and day. Rows are only added; a correction has a later time."""

import json
from collections.abc import Sequence
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.ids import new_id
from quantdesk.options_analytics.models import ContractDay, DayTotals


class OpenInterestDayRow(Base):
    __tablename__ = "open_interest_days"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    underlying_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"))
    day: Mapped[date] = mapped_column(Date)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(Text)
    call_volume: Mapped[int | None] = mapped_column(BigInteger)
    put_volume: Mapped[int | None] = mapped_column(BigInteger)
    ratio_interest: Mapped[float | None] = mapped_column(Float)
    ratio_volume: Mapped[float | None] = mapped_column(Float)
    ratio_modified: Mapped[float | None] = mapped_column(Float)
    problems: Mapped[str] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("underlying_id", "day", "available_at"),)


class OpenInterestRow(Base):
    __tablename__ = "open_interest"

    day_id: Mapped[UUID] = mapped_column(ForeignKey("open_interest_days.id"), primary_key=True)
    option_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    open_interest: Mapped[int | None] = mapped_column(BigInteger)
    volume: Mapped[int | None] = mapped_column(BigInteger)


_PLAIN = [name for name in DayTotals.__dataclass_fields__ if name != "problems"]


def _to_totals(row: OpenInterestDayRow) -> DayTotals:
    return DayTotals(**{name: getattr(row, name) for name in _PLAIN}, problems=json.loads(row.problems))


class OpenInterestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, underlying_id: UUID) -> None:
        key = func.hashtextextended(f"open_interest/{underlying_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, underlying_id: UUID, totals: DayTotals, contracts: Sequence[ContractDay]) -> None:
        plain = {name: getattr(totals, name) for name in _PLAIN}
        problems = json.dumps(dict(totals.problems))
        row = OpenInterestDayRow(id=new_id(), underlying_id=underlying_id, **plain, problems=problems)
        self._session.add(row)
        await self._session.flush()
        self._session.add_all(
            OpenInterestRow(
                day_id=row.id, option_id=c.option_id, open_interest=c.open_interest, volume=c.volume
            )
            for c in contracts
        )
        await self._session.flush()

    async def contracts(
        self, underlying_id: UUID, day: date, as_of: datetime
    ) -> tuple[datetime, dict[UUID, ContractDay]] | None:
        """The newest version that was known at `as_of`, and when it became known."""
        query = select(OpenInterestDayRow).where(
            OpenInterestDayRow.underlying_id == underlying_id,
            OpenInterestDayRow.day == day,
            OpenInterestDayRow.available_at <= as_of,
        )
        row = await self._session.scalar(query.order_by(OpenInterestDayRow.available_at.desc()).limit(1))
        if row is None:
            return None
        found = await self._session.scalars(select(OpenInterestRow).where(OpenInterestRow.day_id == row.id))
        contracts = {c.option_id: ContractDay(c.option_id, c.open_interest, c.volume) for c in found}
        return row.available_at, contracts

    async def totals(self, underlying_id: UUID, first: date, last: date, as_of: datetime) -> list[DayTotals]:
        """In time order."""
        query = (
            select(OpenInterestDayRow)
            .where(
                OpenInterestDayRow.underlying_id == underlying_id,
                OpenInterestDayRow.day.between(first, last),
                OpenInterestDayRow.available_at <= as_of,
            )
            .ext(distinct_on(OpenInterestDayRow.day))
            .order_by(OpenInterestDayRow.day, OpenInterestDayRow.available_at.desc())
        )
        return [_to_totals(row) for row in await self._session.scalars(query)]
