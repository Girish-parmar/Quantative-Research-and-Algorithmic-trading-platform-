"""Add, find, rename and adjust instruments."""

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from quantdesk.core.database import Database
from quantdesk.instruments.chains import OptionChain
from quantdesk.instruments.errors import InstrumentError, InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Source
from quantdesk.instruments.repository import InstrumentRepository, InstrumentRow, to_instrument
from quantdesk.instruments.symbol_map import SymbolMap


class InstrumentService:
    def __init__(self, database: Database) -> None:
        self._database = database

    @asynccontextmanager
    async def _change(self) -> AsyncIterator[AsyncSession]:
        """All or nothing. The database refuses a symbol that another instrument is using."""
        try:
            async with self._database.transaction() as session:
                yield session
        except IntegrityError as error:
            raise InstrumentError("A symbol is already used by another instrument at that time.") from error

    async def add(self, item: Instrument, symbols: Mapping[Source, str]) -> None:
        async with self._change() as session:
            await self._add(session, item, symbols)

    async def add_many(self, items: Sequence[tuple[Instrument, Mapping[Source, str]]]) -> None:
        """All of them or none."""
        async with self._change() as session:
            for item, symbols in items:
                await self._add(session, item, symbols)

    @staticmethod
    async def _add(session: AsyncSession, item: Instrument, symbols: Mapping[Source, str]) -> None:
        await InstrumentRepository(session).add(item)
        names = {**symbols, Source.OWN: item.symbol}
        await SymbolMap(session).add(item.id, names, item.valid_from, item.valid_to)

    async def add_name(self, source: Source, instrument_id: UUID, symbol: str) -> None:
        """A name that a source always had, and that we did not know yet. Twice the same does no harm."""
        async with self._change() as session:
            row = await self._row(session, instrument_id, lock=True)
            names = SymbolMap(session)
            try:
                if await names.symbol(instrument_id, source, row.valid_from) == symbol:
                    return
            except InstrumentNotFoundError:
                await names.add(instrument_id, {source: symbol}, row.valid_from, row.valid_to)
                return
        raise InstrumentError("This source has another name for this instrument already.")

    async def rename(
        self, instrument_id: UUID, symbol: str, symbols: Mapping[Source, str], when: datetime
    ) -> None:
        """A new ticker for the same instrument. Sources that are not given keep their name."""
        names = {**symbols, Source.OWN: symbol}
        async with self._change() as session:
            await self._row(session, instrument_id, lock=True)
            symbol_map = SymbolMap(session)
            await symbol_map.end(instrument_id, when, set(names))
            await symbol_map.add(instrument_id, names, when, None)

    async def adjust(self, old_id: UUID, new: Instrument, symbols: Mapping[Source, str]) -> None:
        """End a contract and start the one that replaces it, for example after a split."""
        async with self._change() as session:
            old = await self._row(session, old_id, lock=True)
            fits = new.adjusted and new.replaces_id == old_id and new.underlying_id == old.underlying_id
            if not fits or old.valid_to is not None or new.valid_from <= old.valid_from:
                raise InstrumentError("The new contract does not fit the one it replaces.")
            old.valid_to = new.valid_from
            await SymbolMap(session).end(old_id, new.valid_from)
            await self._add(session, new, symbols)

    async def get(self, instrument_id: UUID, as_of: datetime) -> Instrument:
        """An ended instrument can still be read, so that old orders stay readable."""
        async with self._database.transaction() as session:
            return await self._read(session, instrument_id, as_of)

    async def get_many(self, instrument_ids: Sequence[UUID], as_of: datetime) -> dict[UUID, Instrument]:
        """The same answers as `get`, with one question to the database. Unknown ones are left out."""
        async with self._database.transaction() as session:
            rows = list(await InstrumentRepository(session).get_many(instrument_ids))
            names = await SymbolMap(session).own_names([row.id for row in rows], as_of)
        return {row.id: to_instrument(row, names[row.id]) for row in rows if row.id in names}

    async def to_symbol(self, instrument_id: UUID, source: Source, as_of: datetime) -> str:
        async with self._database.transaction() as session:
            return await SymbolMap(session).symbol(instrument_id, source, as_of)

    async def from_symbol(self, source: Source, symbol: str, as_of: datetime) -> Instrument:
        async with self._database.transaction() as session:
            instrument_id = await SymbolMap(session).instrument_id(source, symbol, as_of)
            return await self._read(session, instrument_id, as_of)

    async def chain(
        self, underlying_id: UUID, as_of: datetime, *, include_adjusted: bool = False
    ) -> OptionChain:
        async with self._database.transaction() as session:
            rows = list(await InstrumentRepository(session).options_of(underlying_id))
            names = await SymbolMap(session).own_names([row.id for row in rows], as_of)
        contracts = [to_instrument(row, names[row.id]) for row in rows if row.id in names]
        return OptionChain.build(underlying_id, as_of, contracts, include_adjusted=include_adjusted)

    async def _read(self, session: AsyncSession, instrument_id: UUID, as_of: datetime) -> Instrument:
        row = await self._row(session, instrument_id)
        names = await SymbolMap(session).own_names([instrument_id], as_of)
        if instrument_id not in names:
            raise InstrumentNotFoundError("This instrument did not exist yet at that time.")
        return to_instrument(row, names[instrument_id])

    @staticmethod
    async def _row(session: AsyncSession, instrument_id: UUID, *, lock: bool = False) -> InstrumentRow:
        row = await InstrumentRepository(session).get(instrument_id, lock=lock)
        if row is None:
            raise InstrumentNotFoundError("This instrument does not exist.")
        return row
