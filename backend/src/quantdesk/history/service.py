"""Check new data, store it as a version, and serve only what was known at a given time."""

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Bar, Timeframe, TradingCalendar
from quantdesk.core.errors import AppError
from quantdesk.history.errors import BadDataError, DownloadNotFoundError, HistoryError, NoHistoryError
from quantdesk.history.models import (
    Adjustment,
    BarSet,
    Batch,
    Columns,
    Download,
    DownloadState,
    Finding,
    Incoming,
    Series,
    Severity,
)
from quantdesk.history.ports import HistorySource
from quantdesk.history.quality import check_bars
from quantdesk.history.repository import DownloadRepository, DownloadRow, HistoryRepository, to_download
from quantdesk.history.store import HistoryStore
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.instruments.ports import InstrumentReader

_MARKET = "US"
_SHOWN = 200
_PART, _PART_OF_DAYS = timedelta(days=7), timedelta(days=366)
_TRY_AGAIN = timedelta(minutes=2)
_LONGEST_TEXT = 500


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

    async def columns(
        self,
        instrument_ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        adjustment: Adjustment,
        start: datetime,
        *,
        as_of: datetime,
    ) -> dict[UUID, Columns]:
        """Bars of many instruments that start from `start` on and were known at `as_of`.

        An instrument without prices is not in the answer. The caller has checked that they may be used.
        """
        async with self._database.transaction() as session:
            repository = HistoryRepository(session)
            batches = await repository.accepted_for_many(
                instrument_ids, timeframe, source, adjustment, start, as_of
            )
            files = await repository.bar_files(batches)
        return await asyncio.to_thread(self._store.read_columns, files, start, as_of, as_of)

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


class Downloads:
    """Fetches a long period in parts. Each finished part is saved, so a stop loses at most one."""

    def __init__(
        self,
        database: Database,
        clock: Clock,
        instruments: InstrumentReader,
        history: HistoryService,
        sources: Mapping[str, HistorySource],
    ) -> None:
        self._database = database
        self._clock = clock
        self._instruments = instruments
        self._history = history
        self._sources = sources

    async def ask(
        self,
        source: str,
        instrument_id: UUID,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        by: UUID,
        accept_reason: str = "",
    ) -> Download:
        now = self._clock.now()
        if source not in self._sources:
            raise HistoryError("This source is not connected yet.")
        if start >= end:
            raise HistoryError("The period ends before it starts.")
        if end > self._sources[source].newest(now):
            raise HistoryError("The source does not give the latest minutes yet. Choose an earlier end.")
        item = await self._instruments.get(instrument_id, now)
        first = self._sources[source].first_day(item.kind)
        if first is not None and start.date() < first:
            raise HistoryError(f"This source has nothing before {first}. Choose a later start.")
        row = DownloadRow(
            id=uuid4(),
            instrument_id=instrument_id,
            timeframe=timeframe,
            source=source,
            start_at=start,
            end_at=end,
            done_until=start,
            state=DownloadState.ACTIVE,
            missing=0,
            refused=0,
            problem="",
            accept_reason=accept_reason,
            next_try_at=now,
            created_at=now,
            created_by=by,
        )
        async with self._database.transaction() as session:
            await DownloadRepository(session).add(row)
        return to_download(row)

    async def recent(self) -> list[Download]:
        async with self._database.transaction() as session:
            return await DownloadRepository(session).recent(_SHOWN)

    async def stop(self, download_id: UUID) -> Download:
        return await self._switch(download_id, DownloadState.STOPPED)

    async def resume(self, download_id: UUID) -> Download:
        return await self._switch(download_id, DownloadState.ACTIVE)

    async def _switch(self, download_id: UUID, state: DownloadState) -> Download:
        async with self._database.transaction() as session:
            row = await DownloadRepository(session).get(download_id)
            if row is None:
                raise DownloadNotFoundError("This download does not exist.")
            if row.state == DownloadState.DONE:
                raise HistoryError("This download is already finished.")
            row.state, row.next_try_at, row.problem = state, self._clock.now(), ""
            return to_download(row)

    async def run_next(self) -> bool:
        """Work on one download until it is finished, stopped or has a problem. False if none is due."""
        async with self._database.transaction() as session:
            job = await DownloadRepository(session).due(self._clock.now())
        if job is None:
            return False
        job_id, part = job.id, job
        try:
            while more := await self._run_part(part):
                part = more
        except AppError as error:
            state = DownloadState.ACTIVE if error.retryable else DownloadState.FAILED
            await self._pause(job_id, error.message, state)
        except Exception:
            await self._pause(job_id, "An unexpected problem. It is tried again.", DownloadState.ACTIVE)
            raise
        return True

    async def _run_part(self, job: DownloadRow) -> DownloadRow | None:
        """Fetch, check and save one part. Returns the download if there is more to do."""
        source, start = self._sources[job.source], job.done_until
        timeframe = Timeframe(job.timeframe)
        end = min(start + (_PART_OF_DAYS if timeframe is Timeframe.D1 else _PART), job.end_at)
        item = await self._instruments.get(job.instrument_id, self._clock.now())
        symbol = await self._instruments.to_symbol(item.id, source.symbols, end)
        fetched = await source.fetch(symbol, item.kind, timeframe, start, end)
        series = Series(item.id, timeframe, job.source, source.adjustment)
        incoming = Incoming(series, start, end, fetched.bars, fetched.originals)
        missing, refused, problem = 0, 0, ""
        try:
            batch = await self._history.save(incoming, by=job.created_by, accept_reason=job.accept_reason)
            missing = sum(finding.count for finding in batch.findings if finding.check == "missing")
        except BadDataError as error:
            refused, problem = 1, error.message
        async with self._database.transaction() as session:
            row = await DownloadRepository(session).get(job.id)
            if row is None:
                return None
            row.done_until = end
            row.missing += missing
            row.refused += refused
            row.problem = problem[:_LONGEST_TEXT] or (row.problem if row.refused else "")
            if end >= row.end_at and row.state == DownloadState.ACTIVE:
                row.state = DownloadState.DONE
            return row if row.state == DownloadState.ACTIVE else None

    async def _pause(self, download_id: UUID, problem: str, state: DownloadState) -> None:
        async with self._database.transaction() as session:
            row = await DownloadRepository(session).get(download_id)
            if row is not None and row.state == DownloadState.ACTIVE:
                row.state, row.problem = state, problem[:_LONGEST_TEXT]
                row.next_try_at = self._clock.now() + _TRY_AGAIN
