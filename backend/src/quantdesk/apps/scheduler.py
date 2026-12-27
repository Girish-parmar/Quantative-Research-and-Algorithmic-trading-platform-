"""Background work. Start it with: python -m quantdesk.apps.scheduler

The API runs the jobs of `common_jobs` too, so each process can report the other one.
"""

import asyncio
import logging
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

import quantdesk
from quantdesk.apps.wiring import Container, Program, build_container
from quantdesk.core.config import settings_from_environment
from quantdesk.core.database import OutboxPublisher
from quantdesk.core.errors import ErrorCode, SystemProblem
from quantdesk.core.logging import configure_logging, log_event
from quantdesk.operations.backups import BackupService
from quantdesk.operations.service import BACKUP_JOB

_LOGGER = logging.getLogger(__name__)
_SECOND = timedelta(seconds=1)


@dataclass(frozen=True)
class Job:
    name: str
    every: timedelta
    run: Callable[[], Awaitable[object]]
    limit: timedelta | None = 30 * _SECOND
    """A run that takes longer is stopped and reported. None for work that never ends by itself."""
    first_after: timedelta = timedelta(0)


@asynccontextmanager
async def run_jobs(jobs: Iterable[Job]) -> AsyncIterator[None]:
    """Each job has its own loop until the block ends. A failure is logged and the job continues."""
    tasks = [asyncio.create_task(_repeat(job), name=job.name) for job in jobs]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _repeat(job: Job) -> None:
    await asyncio.sleep(job.first_after.total_seconds())
    while True:
        try:
            async with asyncio.timeout(job.limit.total_seconds() if job.limit else None):
                await job.run()
        except Exception:
            _LOGGER.exception("job.failed", extra={"fields": {"job": job.name}})
        await asyncio.sleep(job.every.total_seconds())


def common_jobs(container: Container, process: str) -> list[Job]:
    """Heartbeat, watching the others, sending alerts and saving errors."""
    operations, notifications = container.operations, container.notifications
    return [
        Job("beat", 10 * _SECOND, lambda: operations.beat(process)),
        Job("watch", 10 * _SECOND, operations.watch),
        Job("remember addresses", 60 * _SECOND, notifications.remember_addresses),
        Job("send alerts", 5 * _SECOND, notifications.deliver_due),
        Job("save errors", 5 * _SECOND, operations.save_errors),
    ]


def scheduler_jobs(container: Container) -> list[Job]:
    """The work that only one process does."""
    settings, operations = container.settings, container.operations
    if settings.database.admin_password is None:
        raise SystemProblem(
            "The scheduler needs database.admin_password to make backups.", code=ErrorCode.SYSTEM_CONFIG
        )
    backups = BackupService(container.database, settings.database, settings.operations, container.clock)
    publisher = OutboxPublisher(container.database, container.bus, container.clock)
    samples = []
    if settings.live_prices.source == "sample":
        samples = [
            Job("made-up prices", 600 * _SECOND, container.samples.update, limit=timedelta(minutes=10)),
            Job(
                "made-up options", 600 * _SECOND, container.sample_options.update, limit=timedelta(minutes=10)
            ),
        ]
    return [
        *common_jobs(container, "scheduler"),
        Job("publish events", _SECOND, publisher.publish_pending),
        # The first backup gets a minute, so that a new start does not report it as missing.
        Job("health", 30 * _SECOND, operations.check_health, first_after=60 * _SECOND),
        *samples,
        Job("downloads", 10 * _SECOND, container.downloads.run_next, limit=timedelta(hours=1)),
        Job("account values", 300 * _SECOND, container.performance.close_day, limit=timedelta(minutes=4)),
        Job("clean up", 60 * _SECOND, lambda: operations.run_daily("clean up", operations.clean_up)),
        Job(
            "backup",
            30 * _SECOND,
            lambda: operations.run_daily(BACKUP_JOB, backups.create),
            limit=timedelta(hours=1),
        ),
    ]


async def run(container: Container, jobs: Iterable[Job], name: str) -> None:
    """Work until the process is asked to stop."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    try:
        async with run_jobs(jobs):
            log_event(_LOGGER, logging.INFO, "process.started", process=name)
            await stop.wait()
    finally:
        await container.close()


def prepare(program: Program = Program.OTHER) -> Container:
    """The same beginning for every background process."""
    settings = settings_from_environment(os.environ)
    configure_logging(settings.logging.level, code_version=quantdesk.__version__, mode=settings.trading.mode)
    container = build_container(settings, program=program)
    logging.getLogger().addHandler(container.operations.collector)
    return container


def start(name: str, jobs: Callable[[Container], list[Job]]) -> None:
    container = prepare()
    asyncio.run(run(container, jobs(container), name))


if __name__ == "__main__":
    start("scheduler", scheduler_jobs)
