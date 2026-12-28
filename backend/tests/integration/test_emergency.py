"""The emergency levels with the real database, and what is left when it is gone."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from integration_helpers import LIMIT, add_share, browser, sign_in
from order_samples import NOW
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from test_notifications import FakeChannel
from test_orders import OWNER, Trading, month_of_days

from quantdesk.access.crypto import SecretBox
from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.trader import Trader, name_of
from quantdesk.apps.watchdog import (
    DiskMemory,
    Prices,
    Vault,
    command,
    guard,
    make_watchdog,
    parser,
    watchdog_jobs,
)
from quantdesk.apps.wiring import Alerts, Container, build_container
from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Mode, OrderState, Purpose, Quote
from quantdesk.emergency.errors import EmergencyStateError
from quantdesk.emergency.models import Contact, Event, Level
from quantdesk.emergency.repository import EmergencyRepository, Files
from quantdesk.emergency.watchdog import Watchdog
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument
from quantdesk.portfolio.models import Details

SECOND = timedelta(seconds=1)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


class House(Trading):
    """An account with a trading process, and the watchdog as a process of its own."""

    def __init__(
        self, box: Container, own: Container, account: UUID, item: UUID, clock: SimulatedClock
    ) -> None:
        super().__init__(box, account, item)
        self.clock, self.own = clock, own
        self.trader = Trader(box, account)
        self.trader_lives = True
        self.wake(own)

    def wake(self, own: Container) -> None:
        self.own, self.prices = own, Prices(own)
        self.watchdog: Watchdog = make_watchdog(own, self.prices)

    async def seconds(self, count: int, price: str = "") -> None:
        for _ in range(count):
            self.clock.advance(SECOND)
            if self.trader_lives:
                await self.container.operations.beat(name_of(self.account))
            if price:
                await self.price(price)
                await self.prices.show()
            await self.watchdog.look()

    async def held(self) -> list[D]:
        broker = await self.container.brokers.of(self.account)
        return [item.quantity for item in await broker.positions(self.account)]

    async def bought(self, quantity: int) -> None:
        await self.price("100")
        await self.orders.place(self.wish(quantity))
        await self.price("100")
        await self.hear()
        assert await self.held() == [quantity]

    @property
    def directory(self) -> Path:
        return self.container.settings.emergency.directory

    def type(self, *words: str) -> tuple[int, str]:
        """On the command line, without any database."""
        said: list[str] = []
        key = self.container.settings.security.master_key.get_secret_value()
        return command(parser().parse_args(words), self.directory, key, self.clock, said.append), "\n".join(
            said
        )

    async def level(self) -> Level:
        return await self.container.emergency.level(self.account)


@pytest.fixture
async def house(container: Container, settings: Settings, clock: SimulatedClock) -> AsyncIterator[House]:
    account = (await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(120_000), Details(NOW, "start", "t"))
    await container.brokers.connect(account, BrokerName.SIMULATED, {"cash": "120000"}, by=OWNER)
    await container.portfolio.save_value(account)
    item = await add_share(container)
    await container.livedata.watch(item)
    await month_of_days(container, item)
    await container.orders.reconcile(account)
    own = build_container(settings, clock)
    made = House(container, own, account, item, clock)
    yield made
    await made.watchdog.close()
    await made.own.close()
    if made.own is not own:
        await own.close()


@pytest.fixture
def unreachable(settings: Settings) -> Settings:
    """The same computer, but the database is gone."""
    return settings.model_copy(update={"database": settings.database.model_copy(update={"port": 1})})


@pytest.fixture
async def owner(house: House) -> AsyncIterator[AsyncClient]:
    person = (await house.container.access.invite("olive", Role.OWNER)).user_id
    async with browser(create_app(house.container)) as client:
        client.cookies.set("__Host-session", await sign_in(house.container, person))
        yield client


# ---- the whole way ----


async def test_flatten_from_the_button_to_the_ledger(house: House, owner: AsyncClient) -> None:
    await house.bought(10)
    await house.seconds(1)
    reply = await owner.post("/api/v1/emergency/close", json={"level": "flatten", "reason": "I am afraid"})
    assert [(row["level"], row["source"]) for row in reply.json()] == [("flatten", "app")]
    refused = await house.orders.place(house.wish(-10, "99.90", Purpose.EXIT))
    assert (refused.state, refused.reason) == (
        OrderState.RISK_REFUSED, "The watchdog closes this account now.",
    )  # fmt: skip
    await house.seconds(16, "100")
    assert await house.held() == []
    await house.hear()
    assert await house.container.portfolio.lots(house.account) == {}
    (sale,) = [
        line for line in await house.container.portfolio.history(house.account)
        if line.change.details.purpose == Purpose.EMERGENCY
    ]  # fmt: skip
    assert sale.change.details.strategy_version_id is not None  # the strategy that held it
    await house.seconds(1)
    lines = (await owner.get(f"/api/v1/emergency/{house.account}/events")).json()
    assert [line["level"] for line in lines] == [None, None, "flatten"]
    assert "Every position is closed." in lines[0]["text"]
    # the way back
    path, body = "/api/v1/emergency/normal", {"account_id": str(house.account), "reason": "all is well"}
    early = await owner.post(path, json=body)
    assert (early.status_code, "compared" in early.json()["message"]) == (409, True)
    house.clock.advance(SECOND)
    check = await house.orders.reconcile(house.account)
    assert check.is_clean, check.findings
    reply = await owner.post(path, json=body)
    assert (reply.status_code, reply.json()["level"]) == (200, "normal")
    assert await house.level() is Level.NORMAL
    await house.seconds(1)
    assert Files(house.directory).read(house.account).standing.level is Level.NORMAL
    assert (await house.orders.place(house.wish(1))).state is not OrderState.RISK_REFUSED


async def test_everything_else_is_down(house: House, unreachable: Settings) -> None:
    """The finish line of this task: no application and no database, only the disk and the broker."""
    await house.container.emergency.save_contact(house.account, Contact("+1 555 0100", ""))
    await house.bought(5)
    house.clock.advance(timedelta(seconds=30))
    await house.price("100")
    waiting = await house.orders.place(house.wish(3, "99.50"))
    assert waiting.state is OrderState.ACCEPTED, waiting.reason
    await house.seconds(1)
    house.wake(build_container(unreachable, house.clock))
    house.trader_lives = False
    code, said = house.type("cancel", "--reason", "the screen is frozen")
    assert (code, "the screen is frozen" in said, "does not run" in said) == (2, True, True)
    await house.seconds(1)
    broker = await house.container.brokers.of(house.account)
    assert await broker.open_orders(house.account) == []
    assert house.type("flatten") == (1, "This is serious. Add --yes to flatten for 1 account(s).")
    assert "flatten" in house.type("flatten", "--yes")[1]
    for _ in range(16):
        house.clock.advance(SECOND)
        for one in house.prices._brokers.values():
            assert isinstance(one, SimulatedBroker)
            now, many = house.clock.now(), D(1000)
            await one.on_quote(Quote(house.item, D("99.99"), D("100.01"), many, many, now, now))
        await house.watchdog.look()
    assert await house.held() == []
    assert "Every position is closed." in house.type("status")[1]
    assert "+1 555 0100" in house.type("runbook")[1]
    assert await house.level() is Level.FLATTEN  # the application, if it still runs, sees the disk
    again = build_container(house.container.settings, house.clock)  # the database is back
    await house.own.close()
    house.wake(again)
    await house.seconds(1)
    events = await house.container.emergency.events(house.account)
    assert [e.level for e in reversed(events) if e.level is not None] == [Level.CANCEL, Level.FLATTEN]
    assert {e.source for e in events} == {"command line", "watchdog"}
    assert Files(house.directory).read(house.account).waiting == ()


async def test_lockout_and_a_new_login(house: House, owner: AsyncClient) -> None:
    await house.seconds(1)
    vault = DiskMemory(_vault(house))
    assert [dict(item.login) for item in vault.load()] == [{"cash": "120000"}]
    body = {"level": "lockout", "reason": "a stranger", "account_id": str(house.account)}
    assert (await owner.post("/api/v1/emergency/close", json=body)).status_code == 200
    await house.seconds(2)
    (connection,) = await house.container.brokers.connections()
    assert (connection.locked, vault.load()) == (True, [])
    assert house.type("status")[0] == 1
    house.clock.advance(SECOND)
    with pytest.raises(EmergencyStateError, match="not connected"):
        await house.container.emergency.back_to_normal(house.account, "x", by=OWNER)
    await house.container.brokers.connect(house.account, BrokerName.SIMULATED, {"cash": "120000"}, by=OWNER)
    await house.seconds(8)
    (connection,) = await house.container.brokers.connections()
    assert not connection.locked
    assert await house.level() is Level.LOCKOUT
    assert (await house.orders.reconcile(house.account)).is_clean
    done = await house.container.emergency.back_to_normal(house.account, "new keys", by=OWNER)
    assert done.level is Level.NORMAL


async def test_an_account_that_does_not_exist(house: House, owner: AsyncClient) -> None:
    nobody = str(uuid4())
    body = {"reason": "a test", "account_id": nobody}
    contact = {"phone": "1", "website": "x"}
    for reply in (
        await owner.post("/api/v1/emergency/stop", json=body | {"level": "pause"}),
        await owner.post("/api/v1/emergency/close", json=body | {"level": "flatten"}),
        await owner.put(f"/api/v1/emergency/{nobody}/runbook", json=contact),
    ):
        assert (reply.status_code, reply.json()["message"]) == (404, "This account does not exist.")
    assert await house.level() is Level.NORMAL  # and nobody else was touched


async def test_a_silent_trader(house: House) -> None:
    await house.price("100")
    order = await house.orders.place(house.wish(5, "99.50"))
    await house.seconds(2)
    house.trader_lives = False
    await house.seconds(33)
    broker = await house.container.brokers.of(house.account)
    assert await broker.open_orders(house.account) == []
    await house.hear()
    assert (await house.orders.get(order.id)).state is OrderState.CANCELLED
    assert await house.level() is Level.CANCEL
    assert (await house.orders.place(house.wish(1))).state is OrderState.RISK_REFUSED


async def test_the_trader_cancels_entries_too(house: House) -> None:
    await house.price("100")
    order = await house.orders.place(house.wish(5, "99.50"))
    await house.trader.turn()
    assert (await house.orders.get(order.id)).state is OrderState.ACCEPTED
    await house.container.emergency.raise_to(house.account, Level.CANCEL, "x", by=OWNER)
    await house.trader.turn()
    await house.hear()
    assert (await house.orders.get(order.id)).state is OrderState.CANCELLED


# ---- the levels ----


async def test_a_level_only_goes_up_and_is_told_once(house: House) -> None:
    owner = (await house.container.access.invite("olive", Role.OWNER)).user_id
    await sign_in(house.container, owner)
    emergency = house.container.emergency
    first = await emergency.raise_to(house.account, Level.CANCEL, "one", by=owner)
    for level in (Level.PAUSE, Level.CANCEL):
        assert (await emergency.raise_to(house.account, level, "two", by=owner)).event_id == first.event_id
    assert len(await emergency.events(house.account)) == 1
    async with house.container.database.transaction() as session:
        assert await session.scalar(text("select count(*) from alerts where code = 'EMERGENCY'")) == 1
    with pytest.raises(EmergencyStateError):
        await emergency.raise_to(house.account, Level.NORMAL, "x", by=owner)
    late = Event(uuid4(), house.account, house.clock.now(), "watchdog", "late", Level.PAUSE)
    await emergency.save(late)
    await emergency.save(late)
    assert [(e.level, e.text) for e in await emergency.events(house.account)] == [
        (None, "late"), (Level.CANCEL, "one"),
    ]  # fmt: skip
    assert await emergency.level(house.account) is Level.CANCEL


async def test_the_disk_counts_until_the_database_knows_it(house: House) -> None:
    await house.seconds(1)
    house.type("pause")
    assert await house.level() is Level.PAUSE
    with pytest.raises(EmergencyStateError, match="not reported"):
        await house.container.emergency.back_to_normal(house.account, "x", by=OWNER)
    await house.seconds(1)
    house.clock.advance(SECOND)
    await house.orders.reconcile(house.account)
    await house.container.emergency.back_to_normal(house.account, "x", by=OWNER)
    assert await house.level() is Level.NORMAL  # although the disk still has the old one
    Files(house.directory)._path(house.account).write_text("{")
    assert await house.level() is Level.PAUSE


async def test_the_way_back_does_not_miss_a_new_emergency(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    emergency = house.container.emergency
    await emergency.raise_to(house.account, Level.PAUSE, "one", by=OWNER)
    house.clock.advance(SECOND)
    await house.orders.reconcile(house.account)
    agree = emergency._records.agree_since

    async def slow(*given: Any) -> bool:
        await emergency.raise_to(house.account, Level.CANCEL, "two", by=OWNER)
        return await agree(*given)

    monkeypatch.setattr(emergency._records, "agree_since", slow)
    with pytest.raises(EmergencyStateError, match="a moment ago"):
        await emergency.back_to_normal(house.account, "x", by=OWNER)
    assert await house.level() is Level.CANCEL


async def test_the_database_protects_the_history(house: House) -> None:
    await house.container.emergency.raise_to(house.account, Level.PAUSE, "one", by=OWNER)
    database, now = house.container.database, house.clock.now()
    for statement in ("update emergency_events set level = 0", "delete from emergency_events"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with database.transaction() as session:
                await session.execute(text(statement))
    for wrong in (("watchdog", OWNER), ("app", None)):
        with pytest.raises(IntegrityError, match="ck_emergency_events_normal"):
            async with database.transaction() as session:
                event = Event(uuid4(), house.account, now, wrong[0], "x", Level.NORMAL, wrong[1])
                await EmergencyRepository(session).add(event)


# ---- people ----


async def test_who_may_do_what(house: House, owner: AsyncClient) -> None:
    trader = (await house.container.access.invite("Tess", Role.TRADER)).user_id
    base = "/api/v1/emergency"
    async with browser(create_app(house.container), "10.0.0.7") as client:
        client.cookies.set("__Host-session", await sign_in(house.container, trader))
        stop = await client.post(base + "/stop", json={"level": "cancel", "reason": " x "})
        assert [(row["level"], row["reason"]) for row in stop.json()] == [("cancel", "x")]
        for path, body in (
            ("/close", {"level": "flatten", "reason": "x"}),
            ("/normal", {"account_id": str(house.account), "reason": "x"}),
        ):
            assert (await client.post(base + path, json=body)).status_code == 403
        assert (
            await client.post(base + "/stop", json={"level": "flatten", "reason": "x"})
        ).status_code == 422
        assert (await client.post(base + "/stop", json={"level": "pause", "reason": " "})).status_code == 422
        for _ in range(LIMIT):
            last = await client.get(base)
        assert last.status_code == 429
    for _ in range(LIMIT + 1):
        assert (await owner.get(base)).status_code == 200


async def test_the_runbook(house: House, owner: AsyncClient) -> None:
    path = f"/api/v1/emergency/{house.account}/runbook"
    assert "No phone number" in (await owner.get(path)).json()["contact"]
    contact = {"phone": "+1 555 0100", "website": "https://broker.example"}
    for _ in range(2):
        assert (await owner.put(path, json=contact)).status_code == 204
    found = (await owner.get(path)).json()
    assert (found["phone"], found["website"], len(found["steps"])) == (*contact.values(), 6)


# ---- the disk ----


def _vault(house: House) -> Vault:
    key = house.container.settings.security.master_key.get_secret_value()
    return Vault(house.directory, SecretBox(key))


async def test_nothing_secret_is_readable_on_the_disk(house: House, caplog: pytest.LogCaptureFixture) -> None:
    await house.seconds(1)
    for file in house.directory.iterdir():
        assert b"120000" not in file.read_bytes()
    (known,) = DiskMemory(_vault(house)).load()
    assert (await known.book.symbol(house.item), await known.book.find("nothing")) == ("ACME", None)
    found = await known.book.find("ACME")
    assert isinstance(found, Instrument)
    assert found.id == house.item
    with pytest.raises(InstrumentNotFoundError):
        await known.book.get(uuid4())
    (house.directory / "known.secret").write_bytes(b"broken")
    assert DiskMemory(_vault(house)).load() == []
    _vault(house).write("known.secret", "[1]")
    assert DiskMemory(_vault(house)).load() == []
    assert "memory_unreadable" in caplog.text


async def test_people_are_told_without_the_database(house: House, unreachable: Settings) -> None:
    person = (await house.container.access.invite("olive", Role.OWNER)).user_id
    await sign_in(house.container, person)
    await house.container.user_settings.change("notifications.email", "olive@example.com", by=person)
    channel = FakeChannel("email", "notifications.email")
    house.own.notifications._channels = [channel]
    jobs = {job.name: job for job in watchdog_jobs(house.own, house.watchdog, house.prices)}
    for _ in range(2):
        await jobs["remember people"].run()
    await jobs["look"].run()
    assert house.type("status")[0] == 0
    house.clock.advance(timedelta(minutes=1))
    assert "does not run" in house.type("status")[1]
    alone = build_container(unreachable, house.clock)
    alone.notifications._channels = [channel]
    prices = Prices(alone)
    jobs = {job.name: job for job in watchdog_jobs(alone, make_watchdog(alone, prices), prices)}
    assert alone.notifications.addresses() == {person: {"email": "olive@example.com"}}
    await Alerts(alone.notifications).tell("X", "Look", "Something is wrong.")
    assert [sent[:2] for sent in channel.sent] == [("olive@example.com", "[CRITICAL] Look")]
    await prices.reach(DiskMemory(_vault(house)).load()[0])
    await jobs["prices for the simulated broker"].run()  # it is only written in the log
    await alone.close()


async def test_the_process_starts_and_ends(settings: Settings, house: House) -> None:
    box = build_container(settings, house.clock)
    working = asyncio.create_task(guard(box))
    try:
        await _until(lambda: (house.directory / "known.secret").exists())
        async with asyncio.timeout(10):
            while await house.container.operations.last_beat("watchdog") is None:
                await asyncio.sleep(0.02)
    finally:
        working.cancel()
        with suppress(asyncio.CancelledError):
            await working


async def _until(look: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not look():
            await asyncio.sleep(0.02)
