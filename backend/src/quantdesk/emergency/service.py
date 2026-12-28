"""Changes the level through the application, and tells the rest of it what is allowed.

The level is the higher one of the database and the disk of the watchdog. So a level that was set while the
database was down counts from the first moment.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.emergency.errors import EmergencyStateError
from quantdesk.emergency.models import Contact, Event, Level, Standing
from quantdesk.emergency.ports import Alarm, Disk, Records
from quantdesk.emergency.repository import EmergencyRepository

_SHOWN = 50
_DONE = {
    Level.PAUSE: "New trades are paused",
    Level.CANCEL: "Working entry orders are cancelled",
    Level.FLATTEN: "Every position is being closed",
    Level.LOCKOUT: "The broker is being disconnected",
}


@contextmanager
def _known_account() -> Iterator[None]:
    try:
        yield
    except IntegrityError:
        raise EmergencyStateError("This account does not exist.", code=ErrorCode.INPUT_NOT_FOUND) from None


class EmergencyService:
    def __init__(self, database: Database, clock: Clock, disk: Disk, alarm: Alarm, records: Records) -> None:
        self._database = database
        self._clock = clock
        self._disk = disk
        self._alarm = alarm
        self._records = records

    # ---- what is allowed now ----

    async def standing(self, account_id: UUID) -> Standing:
        async with self._database.transaction() as session:
            saved = (await EmergencyRepository(session).standings()).get(account_id)
        return self._higher(saved or Standing(account_id, Level.NORMAL))

    def _higher(self, saved: Standing) -> Standing:
        local = self._disk.read(saved.account_id)
        waits = any(event.level is not None for event in local.waiting)
        unreadable = local.standing.event_id is None and local.standing.level > Level.NORMAL
        # An old level on the disk is not news: the watchdog follows the database within seconds.
        return max(saved, local.standing, key=lambda s: s.level) if waits or unreadable else saved

    async def level(self, account_id: UUID) -> Level:
        return (await self.standing(account_id)).level

    async def blocks(self, account_id: UUID) -> tuple[str, ...]:
        """Why no new position may begin."""
        found = await self.standing(account_id)
        return (
            () if found.level is Level.NORMAL else (f"An emergency level is on: {found.reason.rstrip('.')}.",)
        )

    async def stops(self, account_id: UUID) -> str:
        """From level 3 on only the watchdog trades, so that two orders never close the same position."""
        found = await self.standing(account_id)
        return "The watchdog closes this account now." if found.level >= Level.FLATTEN else ""

    # ---- changing it ----

    async def raise_to(self, account_id: UUID, level: Level, reason: str, *, by: UUID) -> Standing:
        """Pressing the button twice, or a lower button later, changes nothing."""
        if level is Level.NORMAL:
            raise EmergencyStateError("Use the way back to normal.")
        event = Event(new_id(), account_id, self._clock.now(), "app", reason, level, by)
        with _known_account():
            async with self._database.transaction() as session:
                repository = EmergencyRepository(session)
                await repository.turn(account_id)
                now = (await repository.standings()).get(account_id)
                if now is not None and now.level >= level:
                    return now
                await repository.add(event)
        await self._alarm.tell("EMERGENCY", _DONE[level], reason)
        return Standing(account_id, level, reason, "app", event.at, event.id)

    async def back_to_normal(self, account_id: UUID, reason: str, *, by: UUID) -> Standing:
        """Needs a comparison without differences that was made after the emergency began."""
        found = await self.standing(account_id)
        if found.level is Level.NORMAL:
            return found
        if self._disk.read(account_id).waiting:
            raise EmergencyStateError("The watchdog has not reported everything yet. Try again in a moment.")
        if not await self._records.is_connected(account_id):
            raise EmergencyStateError("The broker is not connected. Connect it first.")
        since = found.at or self._clock.now()
        if not await self._records.agree_since(account_id, since):
            raise EmergencyStateError(
                "The records and the broker have not been compared without a difference since then.",
            )
        event = Event(new_id(), account_id, self._clock.now(), "app", reason, Level.NORMAL, by)
        async with self._database.transaction() as session:
            repository = EmergencyRepository(session)
            await repository.turn(account_id)
            now = (await repository.standings()).get(account_id)
            if now is None or now.event_id != found.event_id:
                raise EmergencyStateError("The level changed a moment ago. Look again.")
            await repository.add(event)
        return Standing(account_id, Level.NORMAL, reason, "app", event.at, event.id)

    # ---- reading ----

    async def events(self, account_id: UUID) -> list[Event]:
        """The newest first."""
        async with self._database.transaction() as session:
            return await EmergencyRepository(session).events(account_id, _SHOWN)

    async def contacts(self) -> dict[UUID, Contact]:
        async with self._database.transaction() as session:
            return await EmergencyRepository(session).contacts()

    async def save_contact(self, account_id: UUID, contact: Contact) -> None:
        with _known_account():
            async with self._database.transaction() as session:
                await EmergencyRepository(session).save_contact(account_id, contact)

    # ---- for the watchdog ----

    async def standings(self) -> dict[UUID, Standing]:
        async with self._database.transaction() as session:
            return await EmergencyRepository(session).standings()

    async def save(self, event: Event) -> None:
        """From the disk of the watchdog. An old lower level never replaces a higher one."""
        async with self._database.transaction() as session:
            repository = EmergencyRepository(session)
            await repository.turn(event.account_id)
            now = (await repository.standings()).get(event.account_id)
            lower = event.level is not None and now is not None and now.level >= event.level
            if lower:
                event = Event(event.id, event.account_id, event.at, event.source, event.text)
            await repository.add(event)
