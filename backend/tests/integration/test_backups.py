from datetime import timedelta
from pathlib import Path

import pytest
from conftest import Services
from sqlalchemy import create_engine, text

from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import DatabaseSettings
from quantdesk.core.database import database_url
from quantdesk.operations.backups import BackupService
from quantdesk.operations.errors import BackupError


@pytest.fixture
def backups(container: Container, services: Services, database_settings: DatabaseSettings) -> BackupService:
    """Uses the PostgreSQL programs inside the database container, as this computer may have others."""
    identity = services.compose("ps", "--quiet", "postgres")
    programs = ("docker", "exec", "-i", "-e", "PGUSER", "-e", "PGPASSWORD", identity)
    return BackupService(
        container.database, database_settings, container.settings.operations, container.clock, programs
    )


async def test_a_backup_is_restored_and_compared_before_it_counts(
    backups: BackupService, container: Container, clock: SimulatedClock, database_settings: DatabaseSettings
) -> None:
    await container.operations.beat("api")
    record = await backups.create()
    file = container.settings.operations.backup_directory / record.file
    assert file.stat().st_size == record.size > 1000
    assert file.stat().st_mode & 0o077 == 0
    assert record.rows >= 1
    assert [b.file for b in await container.operations.backups()] == [record.file]
    owner = create_engine(database_url(database_settings, admin=True))
    with owner.connect() as connection:
        names = connection.execute(text("select datname from pg_database")).scalars().all()
    owner.dispose()
    assert not [name for name in names if "check" in name]


async def test_only_the_newest_backups_are_kept(
    backups: BackupService, container: Container, clock: SimulatedClock, tmp_path: Path
) -> None:
    """The test settings keep two."""
    records = []
    for _ in range(3):
        clock.advance(timedelta(days=1))
        records.append(await backups.create())
    assert {file.name for file in tmp_path.iterdir()} == {record.file for record in records[1:]}
    assert [b.file for b in await container.operations.backups()] == [records[2].file, records[1].file]


async def test_a_damaged_backup_is_refused_and_the_old_ones_stay(
    backups: BackupService, container: Container, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = await backups.create()
    original = BackupService._dump

    async def damaged(self: BackupService, snapshot: str, file: Path) -> None:
        await original(self, snapshot, file)
        file.write_bytes(file.read_bytes()[:-3000])

    monkeypatch.setattr(BackupService, "_dump", damaged)
    with pytest.raises(BackupError):
        await backups.create()
    assert [file.name for file in tmp_path.iterdir()] == [good.file]
    assert len(await container.operations.backups()) == 1


async def test_missing_rows_are_noticed(
    backups: BackupService, container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    await container.operations.beat("api")
    monkeypatch.setattr(BackupService, "_dump_options", ("--exclude-table-data=process_heartbeats",))
    with pytest.raises(BackupError, match="process_heartbeats"):
        await backups.create()


async def test_a_problem_never_shows_the_password(
    backups: BackupService, database_settings: DatabaseSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(BackupService, "_dump_options", ("--no-such-option",))
    with pytest.raises(BackupError) as caught:
        await backups.create()
    assert database_settings.admin_password is not None
    assert database_settings.admin_password.get_secret_value() not in str(caught.value)
