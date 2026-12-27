"""The history of emergencies in the database, and the small files of the watchdog."""

import fcntl
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Integer, String, Text, Uuid, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base
from quantdesk.emergency.models import Contact, Event, Level, Local, Standing

_LOCAL = TypeAdapter(Local)
UNREADABLE = "The file with the emergency level cannot be read, so nothing new begins."


class EmergencyRow(Base):
    """Only added to, never changed."""

    __tablename__ = "emergency_events"

    number: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("portfolio_accounts.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(20))
    person: Mapped[UUID | None] = mapped_column(Uuid)
    level: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)


class ContactRow(Base):
    __tablename__ = "broker_contacts"

    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("portfolio_accounts.id"), primary_key=True)
    phone: Mapped[str] = mapped_column(String(100))
    website: Mapped[str] = mapped_column(String(300))


def _event(row: EmergencyRow) -> Event:
    level = None if row.level is None else Level(row.level)
    return Event(row.id, row.account_id, row.at, row.source, row.text, level, row.person)


class EmergencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def turn(self, account_id: UUID) -> None:
        """One change of level at a time, until the transaction ends."""
        name = func.hashtextextended(f"emergency/{account_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(name)))

    async def add(self, event: Event) -> None:
        values = {
            "id": event.id, "account_id": event.account_id, "at": event.at, "source": event.source,
            "person": event.person, "level": event.level, "text": event.text,
        }  # fmt: skip
        await self._session.execute(
            insert(EmergencyRow).values(values).on_conflict_do_nothing(index_elements=["id"])
        )

    async def standings(self) -> dict[UUID, Standing]:
        newest = (
            select(func.max(EmergencyRow.number))
            .where(EmergencyRow.level.is_not(None))
            .group_by(EmergencyRow.account_id)
        )
        rows = await self._session.scalars(select(EmergencyRow).where(EmergencyRow.number.in_(newest)))
        return {
            row.account_id: Standing(
                row.account_id, Level(row.level or 0), row.text, row.source, row.at, row.id
            )
            for row in rows
        }

    async def events(self, account_id: UUID, limit: int) -> list[Event]:
        rows = await self._session.scalars(
            select(EmergencyRow)
            .where(EmergencyRow.account_id == account_id)
            .order_by(EmergencyRow.number.desc())
            .limit(limit)
        )
        return [_event(row) for row in rows]

    async def contacts(self) -> dict[UUID, Contact]:
        rows = await self._session.scalars(select(ContactRow))
        return {row.account_id: Contact(row.phone, row.website) for row in rows}

    async def save_contact(self, account_id: UUID, contact: Contact) -> None:
        values = {"phone": contact.phone, "website": contact.website}
        await self._session.execute(
            insert(ContactRow)
            .values(account_id=account_id, **values)
            .on_conflict_do_update(index_elements=["account_id"], set_=values)
        )


class Files:
    """The levels on the disk. The watchdog and the command line change them; others only read."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def _path(self, account_id: UUID) -> Path:
        return self._directory / f"{account_id}.json"

    def accounts(self) -> list[UUID]:
        return [UUID(path.stem) for path in sorted(self._directory.glob("*.json"))]

    def read(self, account_id: UUID) -> Local:
        """What cannot be read counts as a pause. No file means that nothing ever happened."""
        try:
            return _LOCAL.validate_json(self._path(account_id).read_bytes())
        except FileNotFoundError:
            return Local(Standing(account_id, Level.NORMAL))
        except (OSError, ValidationError):
            return Local(Standing(account_id, Level.PAUSE, UNREADABLE, "watchdog"))

    def change(self, account_id: UUID, edit: Callable[[Local], Local]) -> Local:
        """All or nothing, and one after the other."""
        path = self._path(account_id)
        self._directory.mkdir(parents=True, exist_ok=True)
        handle = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            old = self.read(account_id)
            changed = edit(old)
            if changed != old:
                new = path.with_suffix(".new")
                with new.open("wb") as file:
                    file.write(_LOCAL.dump_json(changed))
                    file.flush()
                    os.fsync(file.fileno())
                new.replace(path)
            return changed
        finally:
            os.close(handle)
