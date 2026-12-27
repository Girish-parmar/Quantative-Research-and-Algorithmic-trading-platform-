"""Option quotes and their volatility, one set for each day. Rows are only added."""

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, DateTime, Float, ForeignKey, Numeric, Text, UniqueConstraint, Uuid, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.ids import new_id
from quantdesk.volatility.models import ContractVolatility, DayVolatility, Level


class OptionDayRow(Base):
    __tablename__ = "option_quote_days"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    underlying_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"))
    day: Mapped[date] = mapped_column(Date)
    quoted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    underlying_price: Mapped[Decimal] = mapped_column(Numeric)
    rate: Mapped[float] = mapped_column(Float)
    dividend_yield: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(Text)
    implied_volatility: Mapped[float | None] = mapped_column(Float)
    problem: Mapped[str] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("underlying_id", "day", "available_at"),)


class OptionQuoteRow(Base):
    __tablename__ = "option_quotes"

    day_id: Mapped[UUID] = mapped_column(ForeignKey("option_quote_days.id"), primary_key=True)
    option_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    bid: Mapped[Decimal | None] = mapped_column(Numeric)
    ask: Mapped[Decimal | None] = mapped_column(Numeric)
    implied_volatility: Mapped[float | None] = mapped_column(Float)
    delta: Mapped[float | None] = mapped_column(Float)
    problem: Mapped[str] = mapped_column(Text)


_DAY_FIELDS = [name for name in DayVolatility.__dataclass_fields__ if name != "contracts"]
_CONTRACT_FIELDS = list(ContractVolatility.__dataclass_fields__)


class VolatilityRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, underlying_id: UUID) -> None:
        key = func.hashtextextended(f"option_quote_days/{underlying_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(self, item: DayVolatility) -> None:
        row = OptionDayRow(id=new_id(), **{name: getattr(item, name) for name in _DAY_FIELDS})
        self._session.add(row)
        await self._session.flush()
        self._session.add_all(
            OptionQuoteRow(day_id=row.id, **{name: getattr(contract, name) for name in _CONTRACT_FIELDS})
            for contract in item.contracts
        )
        await self._session.flush()

    async def day(self, underlying_id: UUID, day: date, as_of: datetime) -> DayVolatility | None:
        """The newest version that was known at `as_of`."""
        query = select(OptionDayRow).where(
            OptionDayRow.underlying_id == underlying_id,
            OptionDayRow.day == day,
            OptionDayRow.available_at <= as_of,
        )
        row = await self._session.scalar(query.order_by(OptionDayRow.available_at.desc()).limit(1))
        if row is None:
            return None
        quotes = await self._session.scalars(
            select(OptionQuoteRow).where(OptionQuoteRow.day_id == row.id).order_by(OptionQuoteRow.option_id)
        )
        return _to_day(row, quotes)

    async def levels(
        self, underlying_id: UUID, first: date, last: date, as_of: datetime
    ) -> dict[date, Level]:
        query = (
            select(OptionDayRow)
            .where(
                OptionDayRow.underlying_id == underlying_id,
                OptionDayRow.day.between(first, last),
                OptionDayRow.available_at <= as_of,
            )
            .ext(distinct_on(OptionDayRow.day))
            .order_by(OptionDayRow.day, OptionDayRow.available_at.desc())
        )
        rows = await self._session.scalars(query)
        return {row.day: Level(row.implied_volatility, row.available_at, row.source) for row in rows}

    async def versions(
        self, underlying_id: UUID, first: date, last: date, as_of: datetime
    ) -> list[tuple[date, Level]]:
        query = select(OptionDayRow).where(
            OptionDayRow.underlying_id == underlying_id,
            OptionDayRow.day.between(first, last),
            OptionDayRow.available_at <= as_of,
        )
        rows = await self._session.scalars(query)
        return [(row.day, Level(row.implied_volatility, row.available_at, row.source)) for row in rows]


def _to_day(row: OptionDayRow, quotes: Iterable[OptionQuoteRow]) -> DayVolatility:
    contracts = tuple(ContractVolatility(*(getattr(q, name) for name in _CONTRACT_FIELDS)) for q in quotes)
    return DayVolatility(**{name: getattr(row, name) for name in _DAY_FIELDS}, contracts=contracts)
