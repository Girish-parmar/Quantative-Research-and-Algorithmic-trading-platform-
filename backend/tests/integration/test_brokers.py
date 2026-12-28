"""Connections to brokers in the real database. Every broker here is made of code."""

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from broker_contract import order
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, Daily, UsualCosts
from quantdesk.brokers.adapters.simulated import InMemory, SimulatedBroker
from quantdesk.brokers.errors import BrokerLoginError, ConnectionSettingsError
from quantdesk.brokers.models import BrokerAccount, BrokerName
from quantdesk.brokers.ports import BrokerPort
from quantdesk.brokers.service import BrokerService, Login, Names
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Mode, Quote, Side, Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.instruments.models import Instrument, Source

SIM = BrokerName.SIMULATED
OWNER = uuid4()


@pytest.fixture
async def account(container: Container) -> UUID:
    return (await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id


async def test_connect_trade_and_look(container: Container, account: UUID, clock: SimulatedClock) -> None:
    found = await container.brokers.connect(account, SIM, {"cash": "10000"}, by=OWNER)
    assert (found.mode, found.locked) == (Mode.PAPER, False)
    item = await add_share(container)
    broker = await container.brokers.of(account)
    assert isinstance(broker, SimulatedBroker)
    assert await container.brokers.of(account) is broker
    known = await container.instruments.get(item, clock.now())
    one = order((known, 10), limit="100", account=account)
    await broker.submit(one, one.id)
    now = clock.now()
    await broker.on_quote(Quote(item, D(99), D(100), D(50), D(50), now, now))
    status = await container.brokers.status(account)
    assert status.problem == ""
    assert status.account is not None
    day = clock.now().date()
    fees = container.costs.total([container.costs.order("alpaca", known, Side.BUY, D(10), D(100), day)])
    assert status.account.cash == 9000 - fees
    assert [(held.symbol, held.quantity) for held in status.positions] == [("ACME", D(10))]


@pytest.mark.parametrize("cash", ["", "0", "-5", "NaN", "abc", "1e30"])
async def test_a_login_that_cannot_work(container: Container, account: UUID, cash: str) -> None:
    with pytest.raises(ConnectionSettingsError):
        await container.brokers.connect(account, SIM, {"cash": cash}, by=OWNER)
    with pytest.raises(ConnectionSettingsError):
        await container.brokers.connect(account, SIM, {}, by=OWNER)
    assert await container.brokers.connections() == []


async def test_an_account_that_does_not_exist(container: Container) -> None:
    with pytest.raises(ConnectionSettingsError, match="does not exist"):
        await container.brokers.connect(uuid4(), SIM, {"cash": "1"}, by=OWNER)
    with pytest.raises(BrokerLoginError, match="no broker"):
        await container.brokers.of(uuid4())
    async with container.database.transaction() as session:
        assert await session.scalar(text("SELECT count(*) FROM stored_secrets")) == 0


async def test_lock_and_connect_again(container: Container, account: UUID, clock: SimulatedClock) -> None:
    await container.brokers.connect(account, SIM, {"cash": "500"}, by=OWNER)
    old = await container.brokers.of(account)
    await container.brokers.lock(account)
    with pytest.raises(BrokerLoginError, match="locked"):
        await container.brokers.of(account)
    status = await container.brokers.status(account)
    assert (status.connection.locked, status.account) == (True, None)
    assert "locked" in status.problem
    await container.brokers.connect(account, SIM, {"cash": "900"}, by=OWNER)
    new = await container.brokers.of(account)
    assert new is not old
    assert (await new.account(account)).cash == 500  # connecting again never resets the money
    await container.brokers.disconnect(account)
    assert await container.brokers.connections() == []
    with pytest.raises(BrokerLoginError, match="no broker"):
        await container.brokers.of(account)


async def test_two_tasks_get_one_adapter(container: Container, account: UUID) -> None:
    await container.brokers.connect(account, SIM, {"cash": "500"}, by=OWNER)
    first, second = await asyncio.gather(container.brokers.of(account), container.brokers.of(account))
    assert first is second


async def test_the_database_refuses_a_live_account(container: Container, account: UUID) -> None:
    await container.brokers.connect(account, SIM, {"cash": "500"}, by=OWNER)
    with pytest.raises(IntegrityError, match="only_paper"):
        async with container.database.transaction() as session:
            await session.execute(text("UPDATE broker_accounts SET mode = 'live'"))


async def save_days(container: Container, item: Instrument, closes: list[int], volume: int) -> None:
    now = container.clock.now()
    days = [day for day in container.calendar.sessions(now - timedelta(days=60), now) if day.closes < now]
    chosen = days[-len(closes) :]
    prices = [D(close) for close in closes]
    rows = [RawBar(s.opens, s.closes, p, p, p, p, D(volume)) for s, p in zip(chosen, prices, strict=True)]
    series = Series(item.id, Timeframe.D1, "sample", Adjustment.RAW)
    await container.history.save(
        Incoming(series, chosen[0].opens, chosen[-1].closes, tuple(rows), ((b"x", "csv"),)),
        by=OWNER,
        accept_reason="made up",
    )


async def test_a_large_order_gets_a_worse_price(container: Container, clock: SimulatedClock) -> None:
    item = await container.instruments.get(await add_share(container), clock.now())
    assert await container.daily.of(item.id, clock.now()) == Daily()
    await save_days(container, item, [100, 102] * 10 + [100], 1_000_000)
    known = await container.daily.of(item.id, clock.now())
    assert known.volume == 1_000_000
    assert known.volatility == D("0.020317")  # moves of +/- 1.98%, worked out by hand
    terms, now = UsualCosts(container.costs, container.daily), clock.now()
    quote = Quote(item.id, D("99.99"), D("100.01"), D(50), D(50), now, now)
    # half the spread 0.0001 + 0.020317 x the root of (10,000 / 1,000,000) = 0.0021317 of 100
    assert await terms.price(item, Side.BUY, D(10_000), quote) == D("100.22")
    assert await terms.price(item, Side.SELL, D(10_000), quote) == D("99.78")
    assert await container.daily.of(item.id, clock.now() + timedelta(days=30)) == Daily()


async def test_costs_come_from_the_price_list(container: Container, clock: SimulatedClock) -> None:
    item = await container.instruments.get(await add_share(container), clock.now())
    terms = UsualCosts(container.costs, container.daily)
    now = clock.now()
    quote = Quote(item.id, D(99), D(101), D(50), D(50), now, now)
    assert await terms.price(item, Side.BUY, D(10), quote) == 101
    assert await terms.price(item, Side.SELL, D(10), quote) == 99
    day = now.date()
    expected = container.costs.total([container.costs.order("alpaca", item, Side.SELL, D(1000), D(99), day)])
    assert expected > 0
    assert await terms.fees(item, Side.SELL, D(1000), D(99), now) == expected


async def test_routes(container: Container, account: UUID, caplog: pytest.LogCaptureFixture) -> None:
    app = create_app(container)
    owner = browser(app)
    person = await container.access.invite("Owner", Role.OWNER)
    owner.cookies.set("__Host-session", await sign_in(container, person.user_id))
    path = f"/api/v1/brokers/{account}"
    with caplog.at_level(logging.DEBUG):
        reply = await owner.put(path, json={"broker": "simulated", "login": {"cash": "77777"}})
        assert reply.status_code == 200, reply.text
    assert "77777" not in caplog.text + reply.text
    listed: list[dict[str, Any]] = (await owner.get("/api/v1/brokers")).json()
    assert [(c["broker"], c["mode"], c["locked"]) for c in listed] == [("simulated", "paper", False)]
    status = (await owner.get(path + "/status")).json()
    assert (status["account"]["cash"], status["problem"]) == ("77777", "")
    assert (status["positions"], status["open_orders"]) == ([], [])
    wrong = await owner.put(
        path, json={"broker": "simulated", "login": {"cash": "1", "x": "y"}, "mode": "live"}
    )
    assert wrong.status_code == 422
    assert (await owner.put(path, json={"broker": "ibkr", "login": {"a": "b"}})).status_code == 422
    assert (await owner.delete(path)).status_code == 204
    assert (await owner.get(path + "/status")).status_code >= 400
    await owner.aclose()


class WrongKeys(SimulatedBroker):
    async def account(self, account_id: UUID) -> BrokerAccount:
        raise BrokerLoginError("The broker does not know these keys.")


async def test_nothing_is_saved_if_the_broker_does_not_know_the_login(
    container: Container, account: UUID, clock: SimulatedClock
) -> None:
    async def build(account_id: UUID, login: Login) -> BrokerPort:
        names = Names(container.instruments, Source.OWN, clock)
        return WrongKeys(account_id, clock, names, InMemory(D(1)))

    service = BrokerService(container.database, clock, container.secrets, {SIM: build})
    with pytest.raises(BrokerLoginError):
        await service.connect(account, SIM, {"cash": "1"}, by=OWNER)
    assert await service.connections() == []
    async with container.database.transaction() as session:
        assert await session.scalar(text("SELECT count(*) FROM stored_secrets")) == 0


async def test_names_of_a_broker(container: Container, clock: SimulatedClock) -> None:
    item = await add_share(container)
    names = Names(container.instruments, Source.ALPACA, clock)
    assert await names.symbol(item) == "ACME"
    found = await names.find("ACME")
    assert found is not None
    assert found.id == item
    assert await names.find("NOPE") is None
