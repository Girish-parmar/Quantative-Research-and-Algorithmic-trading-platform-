"""Heartbeats, health, the error log, clean-up and daily jobs."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

import quantdesk
from quantdesk.core.clock import Clock
from quantdesk.core.database import Database, delete_old_events
from quantdesk.core.errors import ErrorCode
from quantdesk.core.logging import log_event
from quantdesk.core.redis_bus import RedisBus
from quantdesk.notifications.models import Notice, Severity
from quantdesk.notifications.ports import Notifier
from quantdesk.operations.error_log import ErrorCollector, Occurrences, severity_of
from quantdesk.operations.health import HealthChecks
from quantdesk.operations.models import PROCESSES, BackupRecord, ErrorGroup, HealthReport, ProcessState
from quantdesk.operations.repository import ErrorRow, OperationsRepository

_LOGGER = logging.getLogger(__name__)
_SILENT = timedelta(seconds=30)
_DAY = timedelta(days=1)
# My choice, from here on.
_REPEAT_DATABASE_ALERT = timedelta(minutes=15)
_NEW_INCIDENT = timedelta(hours=1)
_KEEP_EVENTS = timedelta(days=7)
_KEEP_HANDLED = timedelta(days=30)
_JOB_LEASE = timedelta(hours=2)
_RETRY_JOB = timedelta(hours=1)

BACKUP_JOB = "backup"


class OperationsService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        bus: RedisBus,
        notifier: Notifier,
        health: HealthChecks,
    ) -> None:
        self._database = database
        self._clock = clock
        self._bus = bus
        self._notifier = notifier
        self.health = health
        self.collector = ErrorCollector()
        self.watching_since = clock.now()
        self._database_lost_at: datetime | None = None
        self._database_alert_at: datetime | None = None

    # ---- processes ----

    async def beat(self, process: str) -> None:
        async with self._database.transaction() as session:
            await OperationsRepository(session).beat(process, quantdesk.__version__, self._clock.now())

    async def last_beat(self, process: str) -> datetime | None:
        async with self._database.transaction() as session:
            found = (await OperationsRepository(session).heartbeats()).get(process)
        return found.last_beat_at if found else None

    async def beats(self) -> dict[str, datetime]:
        async with self._database.transaction() as session:
            found = await OperationsRepository(session).heartbeats()
        return {name: row.last_beat_at for name, row in found.items()}

    async def watch(self) -> list[str]:
        """Raise an alert for each process that has been silent for 30 seconds, and return their names.

        Every process calls this, so one can report another. Just after a start, the others get
        the same 30 seconds to begin.
        """
        try:
            stopped = await self._find_stopped()
        except (SQLAlchemyError, OSError) as error:
            await self._database_failed(error)
            return []
        self._database_lost_at = self._database_alert_at = None
        return stopped

    async def _find_stopped(self) -> list[str]:
        now = self._clock.now()
        silent_since = now - _SILENT
        stopped = []
        for name in PROCESSES if self.watching_since <= silent_since else ():
            async with self._database.transaction() as session:
                if await OperationsRepository(session).claim_stopped(name, now, silent_since):
                    await self._notifier.raise_alert(_stopped(name), session)
                    stopped.append(name)
        if not stopped:
            await self._database.check()
        return stopped

    async def _database_failed(self, error: Exception) -> None:
        now = self._clock.now()
        self._database_lost_at = self._database_lost_at or now
        log_event(_LOGGER, logging.WARNING, "database.no_answer", problem=type(error).__name__)
        repeat = self._database_alert_at is None or now - self._database_alert_at >= _REPEAT_DATABASE_ALERT
        if now - self._database_lost_at >= _SILENT and repeat:
            self._database_alert_at = now
            await self._notifier.send_directly(_stopped("database"))

    # ---- errors ----

    async def save_errors(self) -> None:
        """Move the collected errors to the database. If that fails, they stay in memory."""
        items = self.collector.take()
        if not items:
            return
        try:
            async with self._database.transaction() as session:
                repository = OperationsRepository(session)
                await repository.lock_errors()
                for item in items:
                    if await self._save_error(repository, item):
                        await self._notifier.raise_alert(_error_notice(item), session)
        except BaseException:
            self.collector.put_back(items)
            raise

    async def _save_error(self, repository: OperationsRepository, item: Occurrences) -> bool:
        """Return True if people should be told: it is new, it came back, or a day has passed."""
        now = self._clock.now()
        row = await repository.error(item.fingerprint)
        if row is None:
            await repository.add_error(
                ErrorRow(
                    fingerprint=item.fingerprint,
                    code=item.code,
                    place=item.place,
                    message=item.message,
                    severity=severity_of(item.code),
                    count=item.count,
                    first_seen=now,
                    last_seen=now,
                    alerted_at=now,
                    trace_id=item.trace_id,
                )
            )
            return True
        tell = now - row.last_seen >= _NEW_INCIDENT or now - row.alerted_at >= _DAY
        row.count += item.count
        row.last_seen, row.message, row.trace_id = now, item.message, item.trace_id
        if tell:
            row.alerted_at = now
        return tell

    async def errors(self, limit: int = 100) -> list[ErrorGroup]:
        async with self._database.transaction() as session:
            return await OperationsRepository(session).errors(limit)

    # ---- health ----

    async def check_health(self) -> None:
        """Send each problem to the error log, which groups it and raises the alert."""
        for item in await self.health.run():
            if item.code is not None:
                self.collector.add(Occurrences(item.code, f"health: {item.name}", item.detail, None))
        await self.save_errors()

    async def report(self) -> HealthReport:
        items = await self.health.run()
        async with self._database.transaction() as session:
            beats = await OperationsRepository(session).heartbeats()
        limit = self._clock.now() - _SILENT
        processes = [
            ProcessState(name, row.code_version, row.last_beat_at, row.last_beat_at > limit)
            if (row := beats.get(name))
            else ProcessState(name, "", None, False)
            for name in PROCESSES
        ]
        ok = all(item.ok for item in items) and all(process.running for process in processes)
        return HealthReport(ok, items, processes, await self.health.versions())

    # ---- clean-up and daily jobs ----

    async def clean_up(self) -> None:
        """Remove old finished events. One that a handler still needs always stays."""
        now = self._clock.now()
        await self._bus.trim(now - _KEEP_EVENTS)
        waiting = await self._bus.oldest_waiting() or now
        async with self._database.transaction() as session:
            await delete_old_events(
                session, published_before=now - _KEEP_EVENTS, handled_before=min(waiting, now - _KEEP_HANDLED)
            )

    async def run_daily(self, job: str, action: Callable[[], Awaitable[object]]) -> None:
        """Run the job if a day has passed, also across restarts. After a failure, try again in an hour."""
        now = self._clock.now()
        async with self._database.transaction() as session:
            if not await OperationsRepository(session).claim_job(job, now, _JOB_LEASE):
                return
        wait = _RETRY_JOB
        try:
            await action()
            wait = _DAY
        finally:
            await self._schedule(job, now + wait)

    async def _schedule(self, job: str, due_at: datetime) -> None:
        async with self._database.transaction() as session:
            await OperationsRepository(session).schedule_job(job, due_at)

    async def request_backup(self) -> None:
        """The scheduler makes it, because only the scheduler has the owner's database password."""
        await self._schedule(BACKUP_JOB, self._clock.now())

    async def backups(self, limit: int = 100) -> list[BackupRecord]:
        async with self._database.transaction() as session:
            return await OperationsRepository(session).backups(limit)


def _stopped(name: str) -> Notice:
    return Notice(
        Severity.CRITICAL,
        ErrorCode.PROCESS_STOPPED,
        f"The {name} has stopped",
        f"The {name} has not answered for {_SILENT.seconds} seconds. Start it again and look at its log.",
    )


def _error_notice(item: Occurrences) -> Notice:
    text = f"{item.message}\nPlace: {item.place}. More of the same are counted in the error log, not sent."
    return Notice(severity_of(item.code), item.code, f"Problem: {item.code}", text, item.trace_id)
