"""Instruments table. The name is kept in the symbol map, because it can change."""

from collections.abc import Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, Uuid, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.instruments.models import Instrument, Kind, Right


class InstrumentRow(Base):
    __tablename__ = "instruments"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    exchange: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))
    multiplier: Mapped[Decimal] = mapped_column(Numeric)
    tick_size: Mapped[Decimal] = mapped_column(Numeric)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    underlying_id: Mapped[UUID | None] = mapped_column(ForeignKey("instruments.id"), index=True)
    expiry: Mapped[date | None] = mapped_column(Date)
    strike: Mapped[Decimal | None] = mapped_column(Numeric)
    right: Mapped[str | None] = mapped_column(String(1))
    adjusted: Mapped[bool]
    replaces_id: Mapped[UUID | None] = mapped_column(ForeignKey("instruments.id"))


_FIELDS = [column.key for column in InstrumentRow.__table__.columns]


def to_row(item: Instrument) -> InstrumentRow:
    return InstrumentRow(**{name: getattr(item, name) for name in _FIELDS})


def to_instrument(row: InstrumentRow, symbol: str) -> Instrument:
    values = {name: getattr(row, name) for name in _FIELDS}
    values["kind"] = Kind(row.kind)
    values["right"] = Right(row.right) if row.right else None
    return Instrument(symbol=symbol, **values)


class InstrumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, item: Instrument) -> None:
        self._session.add(to_row(item))
        await self._session.flush()

    async def get(self, instrument_id: UUID, *, lock: bool = False) -> InstrumentRow | None:
        return await self._session.get(InstrumentRow, instrument_id, with_for_update=lock)

    async def get_many(self, instrument_ids: Sequence[UUID]) -> Iterable[InstrumentRow]:
        query = select(InstrumentRow).where(InstrumentRow.id.in_(instrument_ids))
        return (await self._session.scalars(query)).all()

    async def options_of(self, underlying_id: UUID) -> Iterable[InstrumentRow]:
        return (
            await self._session.scalars(
                select(InstrumentRow).where(InstrumentRow.underlying_id == underlying_id)
            )
        ).all()
