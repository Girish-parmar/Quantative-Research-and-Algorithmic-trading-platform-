"""The independent emergency process. Start it with: python -m quantdesk.apps.watchdog

It has its own connection to each broker and its own memory on the disk. If the application and the database
are down, the person at this computer can still use it from the command line:

    python -m quantdesk.apps.watchdog status
    python -m quantdesk.apps.watchdog cancel --reason "something is wrong"
    python -m quantdesk.apps.watchdog flatten --yes
"""

import argparse
import asyncio
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from quantdesk.access.crypto import SecretBox
from quantdesk.access.errors import SecretUnreadableError
from quantdesk.apps.scheduler import Job, common_jobs, prepare, run
from quantdesk.apps.trader import name_of, show_prices
from quantdesk.apps.wiring import SOURCES, Alerts, Container, Program, UsualCosts, broker_builders
from quantdesk.brokers.adapters.simulated import ShownPrice
from quantdesk.brokers.models import BrokerName, Connection
from quantdesk.brokers.ports import BrokerPort
from quantdesk.brokers.service import Names
from quantdesk.core.clock import Clock, SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Quote, Side
from quantdesk.core.errors import AppError
from quantdesk.core.ids import new_id
from quantdesk.emergency.models import Contact, Event, Known, Level, Local, Pace, Standing
from quantdesk.emergency.repository import Files
from quantdesk.emergency.runbook import text as runbook
from quantdesk.emergency.watchdog import SILENT, Watchdog, WatchdogParts, raised
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument

_LOGGER = logging.getLogger(__name__)
_SECOND = timedelta(seconds=1)
_READ_AGAIN = 5 * _SECOND
_KNOWN, _PEOPLE = "known.secret", "people.secret"
_ALIVE = "watchdog.alive"


# ---- what it remembers ----


@dataclass(frozen=True, slots=True)
class SavedBook:
    """Instruments and their names at one broker. It needs no database."""

    items: Mapping[UUID, tuple[Instrument, str]] = field(default_factory=dict)

    async def get(self, instrument_id: UUID) -> Instrument:
        return self._of(instrument_id)[0]

    async def symbol(self, instrument_id: UUID) -> str:
        return self._of(instrument_id)[1]

    async def find(self, symbol: str) -> Instrument | None:
        return next((item for item, name in self.items.values() if name == symbol), None)

    def _of(self, instrument_id: UUID) -> tuple[Instrument, str]:
        found = self.items.get(instrument_id)
        if found is None:
            raise InstrumentNotFoundError("The watchdog does not know this instrument.")
        return found


@dataclass(frozen=True, slots=True)
class _Record:
    """One account as it is written to the disk."""

    account_id: UUID
    broker: str
    login: dict[str, str]
    connected_at: datetime | None
    contact: Contact
    items: dict[UUID, tuple[Instrument, str]]


_RECORDS = TypeAdapter(list[_Record])
_ADDRESSES = TypeAdapter(dict[UUID, dict[str, str]])


class Vault:
    """Files that only this application can read. They hold logins and addresses."""

    def __init__(self, directory: Path, box: SecretBox) -> None:
        self._directory = directory
        self._box = box

    def read(self, name: str) -> str | None:
        """None if there is nothing, or if it cannot be read any more."""
        try:
            return self._box.decrypt((self._directory / name).read_bytes(), name)
        except FileNotFoundError:
            return None
        except (OSError, SecretUnreadableError):
            _LOGGER.exception("watchdog.memory_unreadable")
            return None

    def write(self, name: str, text: str) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        new = self._directory / f"{name}.new"
        with new.open("wb") as file:
            file.write(self._box.encrypt(text, name))
            file.flush()
            os.fsync(file.fileno())
        new.replace(self._directory / name)


class DiskMemory:
    def __init__(self, vault: Vault) -> None:
        self._vault = vault

    def load(self) -> list[Known]:
        text = self._vault.read(_KNOWN)
        try:
            records = _RECORDS.validate_json(text) if text else []
        except ValidationError:
            _LOGGER.exception("watchdog.memory_unreadable")
            records = []
        return [
            Known(r.account_id, r.broker, r.login, SavedBook(r.items), r.connected_at, r.contact)
            for r in records
        ]

    def keep(self, known: Sequence[Known]) -> None:
        records = [
            _Record(
                k.account_id, k.broker, dict(k.login), k.connected_at, k.contact,
                dict(k.book.items) if isinstance(k.book, SavedBook) else {},
            )
            for k in known
        ]  # fmt: skip
        self._vault.write(_KNOWN, _RECORDS.dump_json(records).decode())

    def forget(self, account_id: UUID) -> None:
        self.keep([item for item in self.load() if item.account_id != account_id])


class DatabaseSide:
    """The accounts, levels and signs of life, read from the database."""

    def __init__(self, container: Container) -> None:
        self._container = container
        self._read_at: datetime | None = None
        self._known: list[Known] = []

    async def known(self) -> Sequence[Known]:
        now = self._container.clock.now()
        if self._read_at is None or now - self._read_at >= _READ_AGAIN:
            contacts = await self._container.emergency.contacts()
            connections = [c for c in await self._container.brokers.connections() if not c.locked]
            self._known = [await self._one(c, contacts.get(c.account_id, Contact())) for c in connections]
            self._read_at = now
        return self._known

    async def _one(self, item: Connection, contact: Contact) -> Known:
        """Everything that is held, ordered or watched. So it also knows what is bought a moment later."""
        box, now = self._container, self._container.clock.now()
        ids = {holder.instrument_id for holder in await box.portfolio.lots(item.account_id)}
        ids |= {leg.instrument_id for order in await box.orders.open(item.account_id) for leg in order.left}
        ids |= {price.instrument_id for price in await box.livedata.prices()}
        names = Names(box.instruments, SOURCES[item.broker], box.clock)
        items = {}
        for instrument_id, found in (await box.instruments.get_many(sorted(ids), now)).items():
            try:
                items[instrument_id] = (found, await names.symbol(instrument_id))
            except InstrumentNotFoundError:
                continue  # this broker does not have it
        login = await box.brokers.login(item.account_id)
        return Known(item.account_id, item.broker, login, SavedBook(items), item.connected_at, contact)

    async def standings(self) -> Mapping[UUID, Standing]:
        return await self._container.emergency.standings()

    async def beats(self) -> Mapping[UUID, datetime]:
        found = await self._container.operations.beats()
        return {
            item.account_id: found[name]
            for item in self._known
            if (name := name_of(item.account_id)) in found
        }

    async def save(self, event: Event) -> None:
        await self._container.emergency.save(event)

    async def lock(self, account_id: UUID) -> None:
        self._read_at = None
        await self._container.brokers.lock(account_id)


# ---- the process ----


class SafeCosts(UsualCosts):
    """Without the database the simulated broker still trades, at the shown price and without fees."""

    async def price(self, item: Instrument, side: Side, quantity: Decimal, quote: Quote) -> Decimal | None:
        try:
            return await super().price(item, side, quantity, quote)
        except (SQLAlchemyError, OSError):
            return await ShownPrice().price(item, side, quantity, quote)

    async def fees(
        self, item: Instrument, side: Side, quantity: Decimal, price: Decimal, at: datetime
    ) -> Decimal | None:
        try:
            return await super().fees(item, side, quantity, price, at)
        except (SQLAlchemyError, OSError):
            return None


class Prices:
    """A simulated broker has no market of its own. While the database works, it gets the live prices."""

    def __init__(self, container: Container) -> None:
        self._container = container
        self._brokers: dict[UUID, BrokerPort] = {}

    async def reach(self, known: Known) -> BrokerPort:
        box = self._container
        builders = broker_builders(
            box.settings, box.clock, lambda _: known.book, SafeCosts(box.costs, box.daily), Program.WATCHDOG
        )
        broker = await builders[BrokerName(known.broker)](known.account_id, known.login)
        self._brokers[known.account_id] = broker
        return broker

    async def show(self) -> None:
        for broker in list(self._brokers.values()):
            await show_prices(self._container, broker)


def make_watchdog(container: Container, prices: Prices) -> Watchdog:
    settings, limits = container.settings, container.settings.order_limits
    vault = _vault(settings.emergency.directory, settings.security.master_key.get_secret_value())
    return Watchdog(
        WatchdogParts(
            Files(settings.emergency.directory),
            DiskMemory(vault),
            DatabaseSide(container),
            prices.reach,
            Alerts(container.notifications),
            container.calendar,
            container.clock,
            Pace(limits.max_price_distance, limits.max_option_spread),
        )
    )


def _vault(directory: Path, key: str) -> Vault:
    return Vault(directory, SecretBox(key))


def watchdog_jobs(container: Container, watchdog: Watchdog, prices: Prices) -> list[Job]:
    settings = container.settings
    directory = settings.emergency.directory
    vault = _vault(directory, settings.security.master_key.get_secret_value())
    saved = vault.read(_PEOPLE)
    if saved:
        container.notifications.restore_addresses(_ADDRESSES.validate_json(saved))

    async def look() -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / _ALIVE).write_text(container.clock.now().isoformat())
        await watchdog.look()

    async def remember_people() -> None:
        await container.notifications.remember_addresses()
        text = _ADDRESSES.dump_json(container.notifications.addresses()).decode()
        if text != vault.read(_PEOPLE):
            vault.write(_PEOPLE, text)

    async def show() -> None:
        try:
            await prices.show()
        except (SQLAlchemyError, OSError, AppError):
            _LOGGER.warning("watchdog.no_prices")

    return [
        *(job for job in common_jobs(container, "watchdog") if job.name != "remember addresses"),
        Job("remember people", 60 * _SECOND, remember_people),
        Job("look", _SECOND, look, limit=120 * _SECOND),
        Job("prices for the simulated broker", _SECOND, show),
    ]


async def guard(container: Container) -> None:
    prices = Prices(container)
    watchdog = make_watchdog(container, prices)
    try:
        await run(container, watchdog_jobs(container, watchdog, prices), "watchdog")
    finally:
        await watchdog.close()


# ---- the command line ----

_COMMANDS = {
    "pause": Level.PAUSE,
    "cancel": Level.CANCEL,
    "flatten": Level.FLATTEN,
    "lockout": Level.LOCKOUT,
}


def command(
    arguments: argparse.Namespace, directory: Path, key: str, clock: Clock, say: Callable[[str], object]
) -> int:
    """Uses only the disk. The watchdog sees the change within a second."""
    files, known = Files(directory), DiskMemory(_vault(directory, key)).load()
    chosen = [item for item in known if arguments.account in {None, item.account_id}]
    if not chosen:
        say("No such account is known here. The watchdog learns the accounts while the database is up.")
        return 1
    if arguments.command == "runbook":
        for item in chosen:
            say(f"Account {item.account_id}:\n{runbook(item.contact)}")
        return 0
    level = _COMMANDS.get(arguments.command)
    if level is not None and level >= Level.FLATTEN and not arguments.yes:
        say(f"This is serious. Add --yes to {arguments.command} for {len(chosen)} account(s).")
        return 1
    for item in chosen:
        local = files.read(item.account_id)
        if level is not None:
            event = Event(new_id(), item.account_id, clock.now(), "command line", arguments.reason, level)
            local = files.change(item.account_id, lambda now, event=event: raised(now, event))  # type: ignore[misc]
        say(_describe(local))
    if not _is_alive(directory, clock):
        say("WARNING: the watchdog itself does not run. Start it: docker compose start watchdog")
        return 2
    return 0


def _describe(local: Local) -> str:
    found = local.standing
    text = f"Account {found.account_id}: {found.level.name.lower()}"
    return "\n".join([f"{text}. {found.reason}" if found.reason else text, *local.said])


def _is_alive(directory: Path, clock: Clock) -> bool:
    try:
        last = datetime.fromisoformat((directory / _ALIVE).read_text())
    except (OSError, ValueError):
        return False
    return clock.now() - last < SILENT


def parser() -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(
        prog="python -m quantdesk.apps.watchdog",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = found.add_subparsers(dest="command")
    for name in ("status", "runbook", *_COMMANDS):
        one = commands.add_parser(name)
        one.add_argument("--account", type=UUID)
        one.add_argument("--reason", default="From the command line.")
        one.add_argument("--yes", action="store_true")
    return found


def main() -> int:
    arguments = parser().parse_args()
    if arguments.command is None:
        asyncio.run(guard(prepare()))
        return 0
    settings = settings_from_environment(os.environ)
    key = settings.security.master_key.get_secret_value()
    return command(arguments, settings.emergency.directory, key, SystemClock(), print)


if __name__ == "__main__":
    raise SystemExit(main())
