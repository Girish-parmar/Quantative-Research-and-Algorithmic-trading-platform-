"""Our own fills, beside the market that was seen when the order was made. Rows are only added."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Numeric, Text, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.domain import Mode, Side
from quantdesk.instruments.models import Kind
from quantdesk.slippage.calibration import Observation
from quantdesk.slippage.models import Market


class SlippageFillRow(Base):
    __tablename__ = "slippage_fills"

    fill_id: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"))
    side: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric)
    price: Mapped[Decimal] = mapped_column(Numeric)
    bid: Mapped[Decimal] = mapped_column(Numeric)
    ask: Mapped[Decimal] = mapped_column(Numeric)
    daily_volume: Mapped[Decimal] = mapped_column(Numeric)
    daily_volatility: Mapped[Decimal] = mapped_column(Numeric)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SlippageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        fill_id: str,
        instrument_id: UUID,
        kind: Kind,
        seen: Observation,
        mode: Mode,
        filled_at: datetime,
    ) -> None:
        """The same fill can be reported twice, and counts once."""
        market = seen.market
        statement = insert(SlippageFillRow).values(
            fill_id=fill_id,
            mode=mode,
            kind=kind,
            instrument_id=instrument_id,
            side=seen.side,
            quantity=seen.quantity,
            price=seen.price,
            bid=market.bid,
            ask=market.ask,
            daily_volume=market.daily_volume,
            daily_volatility=market.daily_volatility,
            filled_at=filled_at,
        )
        await self._session.execute(statement.on_conflict_do_nothing())

    async def seen(self, kind: Kind, mode: Mode, as_of: datetime, limit: int) -> list[Observation]:
        """The newest fills before this moment."""
        rows = (
            select(SlippageFillRow)
            .where(SlippageFillRow.kind == kind, SlippageFillRow.mode == mode)
            .where(SlippageFillRow.filled_at <= as_of)
            .order_by(SlippageFillRow.filled_at.desc(), SlippageFillRow.fill_id)
            .limit(limit)
        )
        return [
            Observation(
                Side(row.side),
                row.quantity,
                row.price,
                Market(row.bid, row.ask, row.daily_volume, row.daily_volatility),
            )
            for row in await self._session.scalars(rows)
        ]
