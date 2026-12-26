"""Database backups. A backup counts only after it was restored and every table compared.

The file holds encrypted secrets, but not the master key. Keep that key somewhere else, because a
backup is of little use without it.
"""

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from quantdesk.core.clock import Clock
from quantdesk.core.config import DatabaseSettings, OperationsSettings
from quantdesk.core.database import Database, database_url
from quantdesk.core.ids import new_id
from quantdesk.core.logging import clean_text
from quantdesk.operations.errors import BackupError
from quantdesk.operations.models import BackupRecord
from quantdesk.operations.repository import OperationsRepository

_ALL = 1_000_000


class BackupService:
    """Runs PostgreSQL's own programs as the database owner. `programs` is put in front of each."""

    _dump_options: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        database: Database,
        owner: DatabaseSettings,
        settings: OperationsSettings,
        clock: Clock,
        programs: Sequence[str] = (),
    ) -> None:
        self._database = database
        self._owner = owner
        self._settings = settings
        self._clock = clock
        self._programs = programs
        self._copy = f"{owner.name}_check"

    async def create(self) -> BackupRecord:
        folder = self._settings.backup_directory
        folder.mkdir(parents=True, exist_ok=True)
        for left_over in folder.glob("*.part"):
            left_over.unlink()
        identity, now = new_id(), self._clock.now()
        final = folder / f"{self._owner.name}-{now:%Y%m%dT%H%M%SZ}-{identity.hex[-6:]}.dump"
        part = final.with_suffix(".part")
        try:
            counts = await self._dump_and_count(part)
            await self._compare(part, counts)
            digest = await asyncio.to_thread(_sha256, part)
            part.rename(final)
        except (SQLAlchemyError, OSError) as error:
            raise BackupError(f"The backup stopped with {type(error).__name__}.") from error
        finally:
            part.unlink(missing_ok=True)
        record = BackupRecord(identity, final.name, final.stat().st_size, sum(counts.values()), digest, now)
        await self._save_and_remove_old(record)
        return record

    async def _dump_and_count(self, part: Path) -> dict[str, int]:
        """Count and dump the same moment, although the application keeps writing."""
        async with self._connect(self._owner.name) as connection:
            await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            snapshot = str(await connection.scalar(text("SELECT pg_export_snapshot()")))
            counts = await _count_rows(connection)
            await self._dump(snapshot, part)
        return counts

    async def _dump(self, snapshot: str, file: Path) -> None:
        handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as output:
            options = ("--format=custom", f"--snapshot={snapshot}", *self._dump_options)
            await self._run("pg_dump", *options, f"--dbname={self._owner.name}", output=output.fileno())
            os.fsync(output.fileno())

    async def _compare(self, file: Path, expected: dict[str, int]) -> None:
        """Restore into a separate database, which is removed afterwards."""
        await self._replace_copy(create=True)
        try:
            with file.open("rb") as source:
                await self._run(
                    "pg_restore", "--exit-on-error", f"--dbname={self._copy}", source=source.fileno()
                )
            async with self._connect(self._copy) as connection:
                found = await _count_rows(connection)
        finally:
            await self._replace_copy(create=False)
        wrong = sorted(name for name in expected.keys() | found if expected.get(name) != found.get(name))
        if wrong:
            raise BackupError(f"The restored copy differs in: {', '.join(wrong)}.")

    async def _replace_copy(self, *, create: bool) -> None:
        async with self._connect(self._owner.name) as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            name = connection.dialect.identifier_preparer.quote(self._copy)
            await connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            if create:
                await connection.execute(text(f"CREATE DATABASE {name}"))

    @asynccontextmanager
    async def _connect(self, database: str) -> AsyncIterator[AsyncConnection]:
        engine = create_async_engine(database_url(self._owner, admin=True).set(database=database))
        try:
            async with engine.connect() as connection:
                yield connection
        finally:
            await engine.dispose()

    async def _run(self, *command: str, source: int | None = None, output: int | None = None) -> None:
        """The password goes through the environment, because other users can see command lines."""
        password = self._owner.admin_password
        environment = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
        environment |= {
            "PGHOST": self._owner.host,
            "PGPORT": str(self._owner.port),
            "PGUSER": self._owner.admin_user,
            "PGPASSWORD": password.get_secret_value() if password else "",
        }
        process = await asyncio.create_subprocess_exec(
            *self._programs,
            *command,
            env=environment,
            stdin=source if source is not None else asyncio.subprocess.DEVNULL,
            stdout=output if output is not None else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, problem = await process.communicate()
        except asyncio.CancelledError:
            process.kill()
            raise
        if process.returncode:
            details = clean_text(problem.decode(errors="replace").strip())[-300:]
            raise BackupError(f"{command[0]} failed: {details}")

    async def _save_and_remove_old(self, record: BackupRecord) -> None:
        async with self._database.transaction() as session:
            repository = OperationsRepository(session)
            await repository.add_backup(record)
            for old in (await repository.backups(_ALL))[self._settings.backups_kept :]:
                (self._settings.backup_directory / old.file).unlink(missing_ok=True)
                await repository.mark_removed(old.id, self._clock.now())


async def _count_rows(connection: AsyncConnection) -> dict[str, int]:
    query = "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    names = (await connection.execute(text(query))).scalars().all()
    quote = connection.dialect.identifier_preparer.quote
    counts = {}
    for name in names:
        counts[name] = int(await connection.scalar(text(f"SELECT count(*) FROM {quote(name)}")) or 0)  # noqa: S608
    return counts


def _sha256(file: Path) -> str:
    with file.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()
