"""Database backups. A backup counts only after it was restored and every table compared.

The file holds encrypted secrets, but not the master key. Keep that key somewhere else, because a
backup is of little use without it.

A copy for another computer is one stream (tar) with the database and the files beside it. infra/backup.sh
encrypts it.
"""

import asyncio
import hashlib
import io
import json
import os
import shutil
import tarfile
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import IO, ClassVar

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
_ABOUT, _DATABASE, _END = "backup.json", "database.dump", "end"
_UNFINISHED = {".new", ".part", ".lock"}
_NEW = ".restoring"
"""Files wait in this folder until the whole copy was read and checked."""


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

    # ---- a whole copy for another computer ----

    async def pack(self, output: IO[bytes], folders: Mapping[str, Path]) -> BackupRecord:
        """The database first. So the files are never older than what the database says about them."""
        record = await self.create()
        dump = self._settings.backup_directory / record.file
        about = json.dumps({"rows": record.rows, "sha256": record.sha256}).encode()
        await asyncio.to_thread(_write, output, about, dump, folders)
        return record

    async def check(self, source: IO[bytes], folders: Mapping[str, Path]) -> int:
        """Reads all of it and says how many files are beside the database."""
        return await asyncio.to_thread(_read, source, folders, None)

    async def unpack(self, source: IO[bytes], folders: Mapping[str, Path]) -> None:
        """Only on a new computer. Nothing is in its place before everything was read and compared."""
        if await self._has_people() or any(_files(folder) for folder in folders.values()):
            raise BackupError("This computer already has data. A copy is only restored to an empty one.")
        waiting = {name: folder / _NEW for name, folder in folders.items()}
        self._settings.backup_directory.mkdir(parents=True, exist_ok=True)
        dump = self._settings.backup_directory / "restoring.part"
        try:
            await asyncio.to_thread(_read, source, waiting, dump)
            await self._load(dump)
            for name, folder in waiting.items():
                for item in folder.iterdir() if folder.exists() else ():
                    item.rename(folders[name] / item.name)
        finally:
            dump.unlink(missing_ok=True)
            for folder in waiting.values():
                await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)

    async def _has_people(self) -> bool:
        async with self._connect(self._owner.name) as connection:
            if await connection.scalar(text("SELECT to_regclass('users')")) is None:
                return False
            return bool(await connection.scalar(text("SELECT count(*) FROM users")))

    async def _load(self, dump: Path) -> None:
        """Under another name first, so that a damaged file changes nothing."""
        await self._replace_copy(create=True)
        with dump.open("rb") as source:
            await self._run("pg_restore", "--exit-on-error", f"--dbname={self._copy}", source=source.fileno())
        async with self._connect("postgres") as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            quote = connection.dialect.identifier_preparer.quote
            here, copy = quote(self._owner.name), quote(self._copy)
            await connection.execute(text(f"DROP DATABASE {here} WITH (FORCE)"))
            await connection.execute(text(f"ALTER DATABASE {copy} RENAME TO {here}"))

    # ---- the daily one ----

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


def _files(folder: Path) -> list[Path]:
    """Without those that another process is just writing."""
    found = (file for file in folder.rglob("*") if file.suffix not in _UNFINISHED)
    return sorted(file for file in found if file.is_file() and not file.is_symlink())


def _write(output: IO[bytes], about: bytes, dump: Path, folders: Mapping[str, Path]) -> None:
    with tarfile.open(fileobj=output, mode="w|") as archive:
        _add(archive, _ABOUT, about)
        archive.add(dump, _DATABASE)
        for name, folder in folders.items():
            for file in _files(folder):
                with file.open("rb") as content:  # another process may put a newer one in its place
                    archive.addfile(
                        archive.gettarinfo(None, f"{name}/{file.relative_to(folder)}", content), content
                    )
        _add(archive, _END, b"")


def _add(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    item = tarfile.TarInfo(name)
    item.size = len(data)
    archive.addfile(item, io.BytesIO(data))


def _read(source: IO[bytes], folders: Mapping[str, Path], dump: Path | None) -> int:
    """Without a place for the database, it only checks."""
    names, about = [], None
    try:
        with tarfile.open(fileobj=source, mode="r|") as archive:
            for item in archive:
                content = archive.extractfile(item)
                if content is None:
                    raise BackupError(f"The copy holds something that is not a file: {item.name}.")
                names.append(item.name)
                if item.name == _ABOUT:
                    about = json.loads(content.read())
                elif item.name == _DATABASE:
                    if about is None or _take(content, dump) != about["sha256"]:
                        raise BackupError("The database in this copy is damaged.")
                elif item.name != _END:
                    place = _place(item.name, folders)
                    _take(content, place if dump else None)
    except (tarfile.TarError, EOFError, ValueError, OSError) as error:
        raise BackupError(f"This copy cannot be read: {error}.") from error
    if names[:2] != [_ABOUT, _DATABASE] or names[-1] != _END:
        raise BackupError("This copy is not whole.")
    return len(names) - 3


def _place(name: str, folders: Mapping[str, Path]) -> Path:
    path = PurePosixPath(name)
    if ".." in path.parts or len(path.parts) < 2 or path.parts[0] not in folders:
        raise BackupError(f"The copy holds an unexpected file: {name}.")
    return folders[path.parts[0]].joinpath(*path.parts[1:])


def _take(content: IO[bytes], place: Path | None) -> str:
    """The fingerprint of what was read, and saved if there is a place for it."""
    digest = hashlib.sha256()
    if place is not None:
        place.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = os.open(place or os.devnull, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "wb") as output:
        while block := content.read(1 << 20):
            digest.update(block)
            output.write(block)
    return digest.hexdigest()
