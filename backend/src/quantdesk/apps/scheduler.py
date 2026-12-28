"""Background work. Start it with: python -m quantdesk.apps.scheduler

infra/backup.sh uses its commands: `copy` writes everything of this app to the output, `check` reads such
a copy, `restore` puts it into an empty app, and `prove` looks whether everything agrees after that.

The API runs the jobs of `common_jobs` too, so each process can report the other one.
"""

import argparse
import asyncio
import logging
import os
import signal
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import quantdesk
from quantdesk.apps.wiring import Container, Program, build_container
from quantdesk.core.config import settings_from_environment
from quantdesk.core.database import OutboxPublisher
from quantdesk.core.errors import AppError, ErrorCode, SystemProblem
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


def backup_service(container: Container) -> BackupService:
    settings = container.settings
    if settings.database.admin_password is None:
        raise SystemProblem(
            "The scheduler needs database.admin_password to make backups.", code=ErrorCode.SYSTEM_CONFIG
        )
    return BackupService(container.database, settings.database, settings.operations, container.clock)


def scheduler_jobs(container: Container) -> list[Job]:
    """The work that only one process does."""
    settings, operations = container.settings, container.operations
    backups = backup_service(container)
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


# ---- a copy for another computer ----


async def problems_after_restore(container: Container) -> list[str]:
    """Nothing trades before this is empty: the ledger, the broker and the master key all agree."""
    if not await container.access.accounts():
        return ["There is no owner. This is an empty app."]
    connected = {item.account_id for item in await container.brokers.connections() if not item.locked}
    found = []
    for account in await container.portfolio.accounts():
        if (await container.portfolio.proof(account.id)).differences:
            found.append(f"{account.name}: the positions do not agree with the ledger.")
        if account.id in connected:
            found += [f"{account.name}: {text}" for text in await _against_broker(container, account.id)]
    return found + [
        f"{name} cannot be read: is MASTER_KEY the old one?" for name in await container.secrets.unreadable()
    ]


async def _against_broker(container: Container, account_id: UUID) -> list[str]:
    try:
        check = await container.orders.reconcile(account_id)
    except AppError as error:
        return [f"the broker could not be asked. {error}"]
    return [f"{finding.subject} {finding.text}".strip() for finding in check.findings]


async def _command(container: Container, command: str) -> int:
    settings, backups = container.settings, backup_service(container)
    folders = {
        "history": settings.history.directory,
        "brokers": settings.brokers.directory,
        "emergency": settings.emergency.directory,
    }  # fmt: skip
    problems = []
    try:
        if command == "copy":
            await backups.pack(sys.stdout.buffer, folders)
        elif command == "check":
            files = await backups.check(sys.stdin.buffer, folders)
            print(f"The copy is whole: the database and {files} files.")
        elif command == "restore":
            await backups.unpack(sys.stdin.buffer, folders)
            print("Everything is in its place.")
        else:
            problems = await problems_after_restore(container)
            print("\n".join(problems) or "The ledger, the broker and the stored secrets agree.")
    except AppError as error:
        problems = [str(error)]
        print(error, file=sys.stderr)
    finally:
        await container.close()
    return 1 if problems else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m quantdesk.apps.scheduler")
    parser.add_argument("command", nargs="?", choices=("copy", "check", "restore", "prove"))
    command = parser.parse_args().command
    if command is None:
        start("scheduler", scheduler_jobs)
        return
    settings = settings_from_environment(os.environ)
    # The output belongs to the copy.
    configure_logging(
        "ERROR", code_version=quantdesk.__version__, mode=settings.trading.mode, stream=sys.stderr
    )
    sys.exit(asyncio.run(_command(build_container(settings), command)))


if __name__ == "__main__":
    main()
