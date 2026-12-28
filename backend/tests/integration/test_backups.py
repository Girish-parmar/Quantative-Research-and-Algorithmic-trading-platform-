import io
import tarfile
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from conftest import Services
from sqlalchemy import create_engine, text
from test_orders import Trading, trading

from quantdesk.access.models import Role
from quantdesk.apps.scheduler import problems_after_restore
from quantdesk.apps.wiring import Container
from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import DatabaseSettings
from quantdesk.core.database import database_url
from quantdesk.core.domain import Mode
from quantdesk.operations.backups import BackupService
from quantdesk.operations.errors import BackupError

__all__ = ["trading"]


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


# ---- a whole copy for another computer ----


def folders(place: Path) -> dict[str, Path]:
    return {name: place / name for name in ("history", "brokers", "emergency")}


async def packed(backups: BackupService, place: Path) -> bytes:
    for name, folder in folders(place).items():
        (folder / "deep").mkdir(parents=True)
        (folder / "deep" / "file").write_text(f"the {name}")
        for unfinished in ("a.new", "a.lock", "a.part"):
            (folder / unfinished).write_text("not whole")
    output = io.BytesIO()
    await backups.pack(output, folders(place))
    return output.getvalue()


def empty_again(alembic_config: Config, settings: DatabaseSettings) -> None:
    """The database of a new computer: the tables are there, but nobody is in them."""
    command.upgrade(alembic_config, "head")
    owner = create_engine(database_url(settings, admin=True))
    with owner.begin() as connection:
        connection.execute(text("truncate users, stored_secrets cascade"))
    owner.dispose()


async def test_a_copy_brings_everything_to_a_new_computer(
    backups: BackupService,
    container: Container,
    alembic_config: Config,
    database_settings: DatabaseSettings,
    tmp_path: Path,
) -> None:
    olive = await container.access.invite("olive", Role.OWNER)
    await container.secrets.save("broker/1", "a word", by=olive.user_id)
    account = await container.portfolio.open_account("Paper", Mode.PAPER, by=olive.user_id)
    copy = await packed(backups, tmp_path / "old")
    assert await backups.check(io.BytesIO(copy), folders(tmp_path)) == 3
    empty_again(alembic_config, database_settings)
    assert await container.access.accounts() == []

    new = tmp_path / "new"
    await backups.unpack(io.BytesIO(copy), folders(new))
    assert [person.name for person in await container.access.accounts()] == ["olive"]
    assert await container.secrets.read("broker/1") == "a word"
    assert [item.id for item in await container.portfolio.accounts()] == [account.id]
    for name, folder in folders(new).items():
        assert (folder / "deep" / "file").read_text() == f"the {name}"
        assert (folder / "deep" / "file").stat().st_mode & 0o077 == 0


async def test_a_copy_never_replaces_what_is_there(
    backups: BackupService, container: Container, alembic_config: Config,
    database_settings: DatabaseSettings, tmp_path: Path,
) -> None:  # fmt: skip
    await container.access.invite("olive", Role.OWNER)
    copy = await packed(backups, tmp_path / "old")
    with pytest.raises(BackupError, match="already has data"):
        await backups.unpack(io.BytesIO(copy), folders(tmp_path / "new"))
    empty_again(alembic_config, database_settings)
    with pytest.raises(BackupError, match="already has data"):
        await backups.unpack(io.BytesIO(copy), folders(tmp_path / "old"))
    assert await container.access.accounts() == []


def changed(copy: bytes, change: Callable[[str, bytes], tuple[str, bytes] | None]) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(copy)) as old, tarfile.open(fileobj=output, mode="w") as new:
        for item in old:
            source = old.extractfile(item)
            found = change(item.name, source.read() if source else b"")
            if found is not None:
                item.name, data = found
                item.size = len(data)
                new.addfile(item, io.BytesIO(data))
    return output.getvalue()


@pytest.mark.parametrize(
    "damage",
    [
        lambda copy: copy[: len(copy) // 2],
        lambda copy: changed(copy, lambda name, data: None if name == "end" else (name, data)),
        lambda copy: changed(copy, lambda name, data: (name, data[::-1] if "dump" in name else data)),
        lambda copy: changed(copy, lambda name, data: (name.replace("history", "../x"), data)),
        lambda copy: changed(copy, lambda name, data: (name.replace("history", "other"), data)),
        lambda _: b"",
    ],
)  # fmt: skip
async def test_a_damaged_copy_is_noticed_and_changes_nothing(
    backups: BackupService,
    container: Container,
    alembic_config: Config,
    database_settings: DatabaseSettings,
    tmp_path: Path,
    damage: Callable[[bytes], bytes],
) -> None:
    await container.access.invite("olive", Role.OWNER)
    copy = damage(await packed(backups, tmp_path / "old"))
    with pytest.raises(BackupError):
        await backups.check(io.BytesIO(copy), folders(tmp_path))
    empty_again(alembic_config, database_settings)
    with pytest.raises(BackupError):
        await backups.unpack(io.BytesIO(copy), folders(tmp_path / "new"))
    assert await container.access.accounts() == []
    assert not [file for folder in folders(tmp_path / "new").values() for file in folder.rglob("*")]


# ---- is everything right after a copy came back? ----


async def test_after_a_restore_everything_agrees(trading: Trading) -> None:
    orders, account = trading.orders, trading.account
    await trading.container.access.invite("olive", Role.OWNER)
    await orders.reconcile(account)
    await orders.place(trading.wish(5))
    await trading.price("100")
    await trading.hear()
    assert await problems_after_restore(trading.container) == []


async def test_after_a_restore_each_problem_is_named(
    trading: Trading, database_settings: DatabaseSettings
) -> None:
    container, account = trading.container, trading.account
    await container.access.invite("olive", Role.OWNER)
    broker = await container.brokers.of(account)
    assert isinstance(broker, SimulatedBroker)
    await broker.charge(D(7))  # the broker went on after the copy was made
    owner = create_engine(database_url(database_settings, admin=True))
    with owner.begin() as connection:
        connection.execute(text("update stored_secrets set secret = 'x'"))
        connection.execute(text("update users set code_secret = 'x'"))
    owner.dispose()
    found = await problems_after_restore(container)
    parts = [
        "Paper",
        f"The stored secret broker.{account} cannot be read",
        "The phone code of olive cannot be read",
    ]
    assert [item.split(":")[0] for item in found] == parts, found


async def test_an_empty_copy_is_not_a_good_one(container: Container) -> None:
    assert await problems_after_restore(container) == ["There is no owner. This is an empty app."]
