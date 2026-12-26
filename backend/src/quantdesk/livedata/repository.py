"""Finished bars, which are only added, and the newest price of each watched instrument."""

from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Numeric, Text, delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.livedata.models import LivePrice

_VALUES = ("available_at", "open", "high", "low", "close", "volume")


class LiveBarRow(Base):
    __tablename__ = "live_bars"

    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(Text, primary_key=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric)
    high: Mapped[Decimal] = mapped_column(Numeric)
    low: Mapped[Decimal] = mapped_column(Numeric)
    close: Mapped[Decimal] = mapped_column(Numeric)
    volume: Mapped[Decimal] = mapped_column(Numeric)


class LivePriceRow(Base):
    """A row without a time is watched, but has no price yet."""

    __tablename__ = "live_prices"

    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    bid: Mapped[Decimal | None] = mapped_column(Numeric)
    ask: Mapped[Decimal | None] = mapped_column(Numeric)
    bid_size: Mapped[Decimal | None] = mapped_column(Numeric)
    ask_size: Mapped[Decimal | None] = mapped_column(Numeric)
    last: Mapped[Decimal | None] = mapped_column(Numeric)
    priced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gap_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


_PRICE = ("bid", "ask", "bid_size", "ask_size", "last", "priced_at", "received_at", "gap_since")


def _to_price(row: LivePriceRow) -> LivePrice | None:
    if row.priced_at is None:
        return None
    return LivePrice(row.instrument_id, **{name: getattr(row, name) for name in _PRICE})


class LiveRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def watch(self, instrument_id: UUID) -> None:
        statement = insert(LivePriceRow).values(instrument_id=instrument_id)
        await self._session.execute(statement.on_conflict_do_nothing())

    async def unwatch(self, instrument_id: UUID) -> None:
        await self._session.execute(delete(LivePriceRow).where(LivePriceRow.instrument_id == instrument_id))

    async def prices(self) -> dict[UUID, LivePrice | None]:
        rows = await self._session.scalars(select(LivePriceRow).order_by(LivePriceRow.instrument_id))
        return {row.instrument_id: _to_price(row) for row in rows}

    async def price(self, instrument_id: UUID) -> LivePrice | None:
        row = await self._session.get(LivePriceRow, instrument_id)
        return _to_price(row) if row else None

    async def save_price(self, price: LivePrice) -> None:
        """Only for a watched instrument. One that was removed does not come back."""
        values = {name: getattr(price, name) for name in _PRICE}
        rows = update(LivePriceRow).where(LivePriceRow.instrument_id == price.instrument_id)
        await self._session.execute(rows.values(**values))

    async def add_bars(self, bars: Iterable[tuple[Timeframe, Bar]]) -> list[tuple[Timeframe, Bar]]:
        """Returns the new ones. A bar that is already saved stays as it is."""
        added = []
        for timeframe, bar in bars:
            values = {name: getattr(bar, name) for name in _VALUES}
            statement = insert(LiveBarRow).values(
                instrument_id=bar.instrument_id,
                timeframe=timeframe,
                start_at=bar.start,
                end_at=bar.end,
                **values,
            )
            new = statement.on_conflict_do_nothing().returning(LiveBarRow.start_at)
            if (await self._session.execute(new)).scalar_one_or_none() is not None:
                added.append((timeframe, bar))
        return added

    async def bars(
        self, instrument_id: UUID, timeframe: Timeframe, start: datetime, end: datetime, as_of: datetime
    ) -> Sequence[Bar]:
        rows = (
            select(LiveBarRow)
            .where(LiveBarRow.instrument_id == instrument_id, LiveBarRow.timeframe == timeframe)
            .where(LiveBarRow.start_at >= start, LiveBarRow.start_at < end)
            .where(LiveBarRow.available_at <= as_of)
            .order_by(LiveBarRow.start_at)
        )
        return [
            Bar(row.instrument_id, row.start_at, row.end_at, *(getattr(row, name) for name in _VALUES))
            for row in await self._session.scalars(rows)
        ]
