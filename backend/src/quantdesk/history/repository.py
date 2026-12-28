"""Tables that describe the data files. Rows are only added, never changed."""

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Identity, Text, Uuid, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.core.domain import Timeframe
from quantdesk.history.models import (
    Adjustment,
    Batch,
    Download,
    DownloadState,
    Finding,
    Series,
    Severity,
    StoredFile,
)


class BatchRow(Base):
    __tablename__ = "history_batches"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    number: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), index=True)
    timeframe: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    adjustment: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted: Mapped[bool]
    accept_reason: Mapped[str] = mapped_column(Text)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    bar_count: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(Uuid)


class FileRow(Base):
    __tablename__ = "history_files"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("history_batches.id"), index=True)
    is_original: Mapped[bool]
    path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)


class DownloadRow(Base):
    __tablename__ = "history_downloads"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    number: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    instrument_id: Mapped[UUID] = mapped_column(ForeignKey("instruments.id"), index=True)
    timeframe: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    done_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(Text)
    missing: Mapped[int] = mapped_column(BigInteger)
    refused: Mapped[int] = mapped_column(BigInteger)
    problem: Mapped[str] = mapped_column(Text)
    accept_reason: Mapped[str] = mapped_column(Text)
    next_try_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID] = mapped_column(Uuid)


def to_download(row: DownloadRow) -> Download:
    return Download(
        id=row.id,
        instrument_id=row.instrument_id,
        timeframe=Timeframe(row.timeframe),
        source=row.source,
        start=row.start_at,
        end=row.end_at,
        done_until=row.done_until,
        state=DownloadState(row.state),
        missing=row.missing,
        refused=row.refused,
        problem=row.problem,
        created_at=row.created_at,
    )


def _finding(values: dict[str, Any]) -> Finding:
    first_at = datetime.fromisoformat(values["first_at"])
    severity = Severity(values["severity"])
    return Finding(values["check"], severity, values["count"], first_at, values["detail"])


def _to_batch(row: BatchRow) -> Batch:
    return Batch(
        id=row.id,
        series=Series(row.instrument_id, Timeframe(row.timeframe), row.source, Adjustment(row.adjustment)),
        start=row.start_at,
        end=row.end_at,
        accepted=row.accepted,
        accept_reason=row.accept_reason,
        findings=tuple(_finding(values) for values in row.findings),
        bar_count=row.bar_count,
        created_at=row.created_at,
    )


class HistoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self, batch: Batch, by: UUID | None, originals: Iterable[StoredFile], bars: Iterable[StoredFile]
    ) -> None:
        findings = [asdict(item) | {"first_at": item.first_at.isoformat()} for item in batch.findings]
        self._session.add(
            BatchRow(
                id=batch.id,
                instrument_id=batch.series.instrument_id,
                timeframe=batch.series.timeframe,
                source=batch.series.source,
                adjustment=batch.series.adjustment,
                start_at=batch.start,
                end_at=batch.end,
                accepted=batch.accepted,
                accept_reason=batch.accept_reason,
                findings=findings,
                bar_count=batch.bar_count,
                created_at=batch.created_at,
                created_by=by,
            )
        )
        await self._session.flush()
        for is_original, files in ((True, originals), (False, bars)):
            for file in files:
                self._session.add(
                    FileRow(id=uuid4(), batch_id=batch.id, is_original=is_original, **asdict(file))
                )

    async def batches(self, instrument_id: UUID, limit: int) -> list[Batch]:
        rows = select(BatchRow).where(BatchRow.instrument_id == instrument_id)
        found = await self._session.scalars(rows.order_by(BatchRow.number.desc()).limit(limit))
        return [_to_batch(row) for row in found]

    async def accepted(
        self, series: Series, start: datetime, end: datetime, version: UUID | None
    ) -> Sequence[BatchRow]:
        """Oldest first, up to and including the asked version."""
        query = select(BatchRow).where(
            BatchRow.accepted.is_(True),
            BatchRow.instrument_id == series.instrument_id,
            BatchRow.timeframe == series.timeframe,
            BatchRow.source == series.source,
            BatchRow.adjustment == series.adjustment,
        )
        if version is not None:
            number = select(BatchRow.number).where(BatchRow.id == version).scalar_subquery()
            query = query.where(BatchRow.number <= number)
        overlap = query.where(BatchRow.start_at < end, BatchRow.end_at > start)
        return (await self._session.scalars(overlap.order_by(BatchRow.number))).all()

    async def accepted_for_many(
        self,
        instrument_ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        adjustment: Adjustment,
        start: datetime,
        end: datetime,
    ) -> Sequence[BatchRow]:
        query = select(BatchRow).where(
            BatchRow.accepted.is_(True),
            BatchRow.instrument_id.in_(instrument_ids),
            BatchRow.timeframe == timeframe,
            BatchRow.source == source,
            BatchRow.adjustment == adjustment,
            BatchRow.start_at < end,
            BatchRow.end_at > start,
        )
        return (await self._session.scalars(query.order_by(BatchRow.number))).all()

    async def bar_files(self, batches: Sequence[BatchRow]) -> list[tuple[int, StoredFile]]:
        numbers = {row.id: row.number for row in batches}
        query = select(FileRow).where(FileRow.batch_id.in_(numbers), FileRow.is_original.is_(False))
        rows = await self._session.scalars(query.order_by(FileRow.path, FileRow.batch_id))
        return [(numbers[row.batch_id], StoredFile(row.path, row.sha256, row.size)) for row in rows]


class DownloadRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, row: DownloadRow) -> None:
        self._session.add(row)
        await self._session.flush()

    async def get(self, download_id: UUID) -> DownloadRow | None:
        return await self._session.get(DownloadRow, download_id, with_for_update=True)

    async def due(self, now: datetime) -> DownloadRow | None:
        """The one that waits longest."""
        rows = select(DownloadRow).where(DownloadRow.state == DownloadState.ACTIVE)
        order = (DownloadRow.next_try_at, DownloadRow.number)
        return await self._session.scalar(
            rows.where(DownloadRow.next_try_at <= now).order_by(*order).limit(1)
        )

    async def recent(self, limit: int) -> list[Download]:
        rows = select(DownloadRow).order_by(DownloadRow.number.desc()).limit(limit)
        return [to_download(row) for row in await self._session.scalars(rows)]
