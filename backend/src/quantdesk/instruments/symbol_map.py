"""Our ID to and from each broker's name. The database allows a name one instrument at a time."""

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Identity, Select, String, or_, select, update
from sqlalchemy.dialects.postgresql import ExcludeConstraint, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import ColumnElement, literal_column

from quantdesk.core.database import Base
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Source

_PERIOD: ColumnElement[object] = literal_column("tstzrange(valid_from, valid_to)")


class BrokerSymbolRow(Base):
    __tablename__ = "broker_symbols"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"))
    source: Mapped[str] = mapped_column(String(10))
    symbol: Mapped[str] = mapped_column(String(40))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ExcludeConstraint(
            ("source", "="), ("symbol", "="), (_PERIOD, "&&"), name="ex_broker_symbols_symbol", using="gist"
        ),
        ExcludeConstraint(
            ("source", "="),
            ("instrument_id", "="),
            (_PERIOD, "&&"),
            name="ex_broker_symbols_instrument",
            using="gist",
        ),
    )


class SymbolMap:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self, instrument_id: UUID, symbols: Mapping[Source, str], start: datetime, end: datetime | None
    ) -> None:
        self._session.add_all(
            BrokerSymbolRow(
                instrument_id=instrument_id, source=source, symbol=symbol, valid_from=start, valid_to=end
            )
            for source, symbol in symbols.items()
        )
        await self._session.flush()

    async def end(self, instrument_id: UUID, when: datetime, sources: set[Source] | None = None) -> None:
        """Close the current names, or only those of the given sources."""
        statement = update(BrokerSymbolRow).where(
            BrokerSymbolRow.instrument_id == instrument_id, BrokerSymbolRow.valid_to.is_(None)
        )
        if sources is not None:
            statement = statement.where(BrokerSymbolRow.source.in_(sources))
        await self._session.execute(statement.values(valid_to=when))

    async def symbol(self, instrument_id: UUID, source: Source, as_of: datetime) -> str:
        query = self._valid_at(as_of).where(
            BrokerSymbolRow.instrument_id == instrument_id, BrokerSymbolRow.source == source
        )
        row = (await self._session.scalars(query)).one_or_none()
        if row is None:
            raise InstrumentNotFoundError(f"This instrument has no {source} symbol at that time.")
        return row.symbol

    async def instrument_id(self, source: Source, symbol: str, as_of: datetime) -> UUID:
        query = self._valid_at(as_of).where(
            BrokerSymbolRow.source == source, BrokerSymbolRow.symbol == symbol
        )
        row = (await self._session.scalars(query)).one_or_none()
        if row is None:
            raise InstrumentNotFoundError(f"There is no {source} symbol with this name at that time.")
        return row.instrument_id

    async def own_names(self, instrument_ids: list[UUID], as_of: datetime) -> dict[UUID, str]:
        """The name at that time, or the last one before it for an instrument that has ended."""
        query = (
            select(BrokerSymbolRow.instrument_id, BrokerSymbolRow.symbol)
            .ext(distinct_on(BrokerSymbolRow.instrument_id))
            .where(
                BrokerSymbolRow.source == Source.OWN,
                BrokerSymbolRow.instrument_id.in_(instrument_ids),
                BrokerSymbolRow.valid_from <= as_of,
            )
            .order_by(BrokerSymbolRow.instrument_id, BrokerSymbolRow.valid_from.desc())
        )
        return {row[0]: row[1] for row in await self._session.execute(query)}

    @staticmethod
    def _valid_at(as_of: datetime) -> Select[BrokerSymbolRow]:
        end = BrokerSymbolRow.valid_to
        return select(BrokerSymbolRow).where(
            BrokerSymbolRow.valid_from <= as_of, or_(end.is_(None), end > as_of)
        )
