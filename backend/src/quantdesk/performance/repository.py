"""The best and worst moment of closed trades, so that old minute prices are read only once."""

from collections.abc import Iterable, Mapping
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, Numeric, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.performance.models import Excursion, Trade


class ExcursionRow(Base):
    __tablename__ = "trade_excursions"

    trade_id: Mapped[UUID] = mapped_column(ForeignKey("ledger_transactions.id"), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    """The newest change of the trade. A later fee makes a new line."""
    best: Mapped[Decimal] = mapped_column(Numeric)
    worst: Mapped[Decimal] = mapped_column(Numeric)
    prices: Mapped[int] = mapped_column(Integer)


class PerformanceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def excursions(self, trades: Iterable[Trade]) -> dict[UUID, Excursion]:
        wanted = {trade.id: trade.last_number for trade in trades}
        rows = await self._session.scalars(select(ExcursionRow).where(ExcursionRow.trade_id.in_(wanted)))
        return {
            row.trade_id: Excursion(row.best, row.worst, row.prices)
            for row in rows
            if wanted[row.trade_id] == row.last_number
        }

    async def add(self, found: Mapping[tuple[UUID, int], Excursion]) -> None:
        values = [
            {"trade_id": key, "last_number": number, "best": e.best, "worst": e.worst, "prices": e.prices}
            for (key, number), e in found.items()
        ]
        if values:
            await self._session.execute(insert(ExcursionRow).values(values).on_conflict_do_nothing())
