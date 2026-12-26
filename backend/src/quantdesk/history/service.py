"""Check new data, store it as a version, and serve only what was known at a given time."""

import asyncio
from collections.abc import Sequence
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Bar, TradingCalendar
from quantdesk.history.errors import BadDataError, HistoryError, NoHistoryError
from quantdesk.history.models import BarSet, Batch, Finding, Incoming, Series, Severity
from quantdesk.history.quality import check_bars
from quantdesk.history.repository import HistoryRepository
from quantdesk.history.store import HistoryStore
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.instruments.ports import InstrumentReader

_MARKET = "US"
_SHOWN = 200


class HistoryService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        instruments: InstrumentReader,
        calendar: TradingCalendar,
        store: HistoryStore,
    ) -> None:
        self._database = database
        self._clock = clock
        self._instruments = instruments
        self._calendar = calendar
        self._store = store

    async def save(self, incoming: Incoming, *, by: UUID | None, accept_reason: str = "") -> Batch:
        """Keep the original, check the bars, and store them only if they are good.

        A reason lets suspicious data in, because a jump can be real. It never lets in an error.
        """
        series, now = incoming.series, self._clock.now()
        item = await self._usable(series.instrument_id)
        findings = await asyncio.to_thread(
            check_bars,
            incoming.bars,
            series.timeframe,
            item.kind,
            incoming.start,
            incoming.end,
            self._calendar,
            now,
        )
        problems = [f for f in findings if _blocks(f, accept_reason)]
        batch = Batch(
            id=uuid4(),
            series=series,
            start=incoming.start,
            end=incoming.end,
            accepted=not problems,
            accept_reason=accept_reason.strip(),
            findings=tuple(findings),
            bar_count=len(incoming.bars),
            created_at=now,
        )
        await self._write(batch, incoming, item, by)
        if problems:
            text = " ".join(f"{f.check} ({f.count}): {f.detail}" for f in problems)
            errors = any(f.severity is Severity.ERROR for f in problems)
            advice = "Correct the source." if errors else "If it is real, add it again with a reason."
            raise BadDataError(f"This data was refused. {text}", action=advice)
        return batch

    async def _write(self, batch: Batch, incoming: Incoming, item: Instrument, by: UUID | None) -> None:
        """Files first. A file without a row does no harm, but a row without its file would."""
        save = self._store.save_raw
        originals = [await asyncio.to_thread(save, data, ending) for data, ending in incoming.originals]
        files = []
        if batch.accepted:
            bars = [bar.checked(item.id) for bar in incoming.bars]
            timeframe = batch.series.timeframe
            files = await asyncio.to_thread(self._store.save_bars, _MARKET, item.kind, timeframe, bars)
        async with self._database.transaction() as session:
            await HistoryRepository(session).add(batch, by, originals, files)

    async def bars(
        self, series: Series, start: datetime, end: datetime, *, as_of: datetime, version: UUID | None = None
    ) -> BarSet:
        """Bars that start in the period and were known at `as_of`. Give `version` to repeat an old result."""
        await self._usable(series.instrument_id)
        async with self._database.transaction() as session:
            repository = HistoryRepository(session)
            batches = await repository.accepted(series, start, end, version)
            files = await repository.bar_files(batches)
        bars = await asyncio.to_thread(self._store.read_bars, files, start, end, as_of)
        if not bars:
            raise NoHistoryError("There are no prices for this period.", action="Download them first.")
        expected = await asyncio.to_thread(self._expected, series, start, end, as_of)
        version = version or batches[-1].id
        missing = expected - len(bars)
        return BarSet(series, as_of, tuple(bars), version, _fingerprint(bars), missing)

    async def batches(self, instrument_id: UUID) -> list[Batch]:
        async with self._database.transaction() as session:
            return await HistoryRepository(session).batches(instrument_id, _SHOWN)

    def _expected(self, series: Series, start: datetime, end: datetime, as_of: datetime) -> int:
        return sum(
            bar_start < end and bar_end <= as_of
            for session in self._calendar.sessions(start, end)
            for bar_start, bar_end in session.bar_times(series.timeframe)
        )

    async def _usable(self, instrument_id: UUID) -> Instrument:
        item = await self._instruments.get(instrument_id, self._clock.now())
        if item.kind is Kind.FUTURE:
            raise HistoryError(
                "The trading hours of futures are not set up yet, so their prices are refused."
            )
        return item


def _blocks(finding: Finding, reason: str) -> bool:
    if finding.severity is Severity.SUSPICIOUS:
        return not reason.strip()
    return finding.severity is Severity.ERROR


def _fingerprint(bars: Sequence[Bar]) -> str:
    digest = sha256()
    for bar in bars:
        prices = (bar.open, bar.high, bar.low, bar.close, bar.volume)
        times = (bar.start, bar.end, bar.available_at)
        parts = [
            str(bar.instrument_id),
            *(t.isoformat() for t in times),
            *(f"{p.normalize():f}" for p in prices),
        ]
        digest.update("|".join(parts).encode() + b"\n")
    return digest.hexdigest()
