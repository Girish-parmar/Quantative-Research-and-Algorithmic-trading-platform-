"""Tables for heartbeats, errors, daily jobs and backups."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, String, Text, Uuid, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.notifications.models import Severity
from quantdesk.operations.models import BackupRecord, ErrorGroup

_TIME = DateTime(timezone=True)
_ERRORS_LOCK = 7_301_002


class HeartbeatRow(Base):
    __tablename__ = "process_heartbeats"

    process: Mapped[str] = mapped_column(String(50), primary_key=True)
    code_version: Mapped[str] = mapped_column(String(50))
    last_beat_at: Mapped[datetime] = mapped_column(_TIME)
    alerted_at: Mapped[datetime | None] = mapped_column(_TIME)


class ErrorRow(Base):
    __tablename__ = "errors"

    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    code: Mapped[str] = mapped_column(String(50))
    place: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(10))
    count: Mapped[int] = mapped_column(BigInteger)
    first_seen: Mapped[datetime] = mapped_column(_TIME)
    last_seen: Mapped[datetime] = mapped_column(_TIME, index=True)
    alerted_at: Mapped[datetime] = mapped_column(_TIME)
    trace_id: Mapped[str | None] = mapped_column(String(26))


class JobRow(Base):
    __tablename__ = "job_runs"

    job: Mapped[str] = mapped_column(String(50), primary_key=True)
    due_at: Mapped[datetime] = mapped_column(_TIME)


class BackupRow(Base):
    __tablename__ = "backups"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    file: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(_TIME)
    removed_at: Mapped[datetime | None] = mapped_column(_TIME)


class OperationsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ---- heartbeats ----

    async def beat(self, process: str, version: str, now: datetime) -> None:
        values = {"code_version": version, "last_beat_at": now, "alerted_at": None}
        statement = insert(HeartbeatRow).values(process=process, **values)
        await self._session.execute(statement.on_conflict_do_update(index_elements=["process"], set_=values))

    async def heartbeats(self) -> dict[str, HeartbeatRow]:
        return {row.process: row for row in await self._session.scalars(select(HeartbeatRow))}

    async def claim_stopped(self, process: str, now: datetime, silent_since: datetime) -> bool:
        """True for exactly one caller for each stop. A process that never started counts as silent."""
        row = {"process": process, "code_version": "", "last_beat_at": silent_since}
        await self._session.execute(insert(HeartbeatRow).values(**row).on_conflict_do_nothing())
        statement = (
            update(HeartbeatRow)
            .where(
                HeartbeatRow.process == process,
                HeartbeatRow.alerted_at.is_(None),
                HeartbeatRow.last_beat_at <= silent_since,
            )
            .values(alerted_at=now)
            .returning(HeartbeatRow.process)
        )
        return await self._session.scalar(statement) is not None

    # ---- errors ----

    async def error(self, fingerprint: str) -> ErrorRow | None:
        return await self._session.get(ErrorRow, fingerprint, with_for_update=True)

    async def lock_errors(self) -> None:
        """One writer at a time, so that two processes cannot both think that an error is new."""
        await self._session.execute(select(func.pg_advisory_xact_lock(_ERRORS_LOCK)))

    async def add_error(self, row: ErrorRow) -> None:
        self._session.add(row)
        await self._session.flush()

    async def errors(self, limit: int) -> list[ErrorGroup]:
        rows = await self._session.scalars(select(ErrorRow).order_by(ErrorRow.last_seen.desc()).limit(limit))
        return [
            ErrorGroup(
                fingerprint=row.fingerprint,
                code=row.code,
                place=row.place,
                message=row.message,
                severity=Severity(row.severity),
                count=row.count,
                first_seen=row.first_seen,
                last_seen=row.last_seen,
                trace_id=row.trace_id,
            )
            for row in rows
        ]

    # ---- daily jobs ----

    async def claim_job(self, job: str, now: datetime, lease: timedelta) -> bool:
        """True for one caller when the job is due. If that process stops, it is due again after `lease`."""
        await self._session.execute(insert(JobRow).values(job=job, due_at=now).on_conflict_do_nothing())
        statement = update(JobRow).where(JobRow.job == job, JobRow.due_at <= now).values(due_at=now + lease)
        return await self._session.scalar(statement.returning(JobRow.job)) is not None

    async def schedule_job(self, job: str, due_at: datetime) -> None:
        statement = insert(JobRow).values(job=job, due_at=due_at)
        await self._session.execute(
            statement.on_conflict_do_update(index_elements=["job"], set_={"due_at": due_at})
        )

    # ---- backups ----

    async def add_backup(self, item: BackupRecord) -> None:
        self._session.add(
            BackupRow(
                id=item.id,
                file=item.file,
                size=item.size,
                rows=item.rows,
                sha256=item.sha256,
                created_at=item.created_at,
            )
        )
        await self._session.flush()

    async def backups(self, limit: int) -> list[BackupRecord]:
        """Newest first, without the ones that were removed."""
        query = select(BackupRow).where(BackupRow.removed_at.is_(None))
        rows = await self._session.scalars(query.order_by(BackupRow.created_at.desc()).limit(limit))
        return [BackupRecord(r.id, r.file, r.size, r.rows, r.sha256, r.created_at) for r in rows]

    async def mark_removed(self, backup_id: UUID, now: datetime) -> None:
        await self._session.execute(update(BackupRow).where(BackupRow.id == backup_id).values(removed_at=now))
