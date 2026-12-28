"""An Alpaca paper account in the whole application, with a stand-in for Alpaca on this computer."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID

import httpx
import pytest
from alpaca_exchange import KEYS, Exchange
from integration_helpers import browser, sign_in
from order_samples import NOW
from sqlalchemy import text
from test_orders import OWNER, Trading, month_of_days

from quantdesk.access.models import Role
from quantdesk.apps import wiring
from quantdesk.apps.api import create_app
from quantdesk.apps.marketdata import live_prices
from quantdesk.apps.trader import Trader
from quantdesk.apps.watchdog import Prices, make_watchdog
from quantdesk.apps.wiring import Container, build_container
from quantdesk.brokers.adapters.alpaca import AlpacaBroker
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Mode, OrderState, Purpose
from quantdesk.core.errors import BrokerError
from quantdesk.core.logging import clean_text
from quantdesk.emergency.models import Level
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository
from quantdesk.portfolio.models import Details


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


class House(Trading):
    exchange: Exchange

    async def price(self, middle: str) -> None:
        now, cent = self.container.clock.now(), D("0.01")
        bid, ask, many = D(middle) - cent, D(middle) + cent, D(1000)
        async with self.container.database.transaction() as session:
            await LiveRepository(session).save_price(
                LivePrice(self.item, bid, ask, many, many, None, now, now, None)
            )
        self.exchange.quote("ACME", str(bid), str(ask), 1000)

    async def filled(self, order_id: str) -> None:
        async with asyncio.timeout(10):
            while (await self.orders.get(order_id)).state is not OrderState.FILLED:
                await asyncio.sleep(0.02)


@pytest.fixture
async def house(
    container: Container, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[House]:
    exchange = Exchange(clock)

    async def sleep(seconds: float) -> None:
        clock.advance(timedelta(seconds=seconds))

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(exchange._handle))

    def make(*given: Any, **named: Any) -> AlpacaBroker:
        return AlpacaBroker(*given, **named, client=client(), connect=exchange.connect, sleep=sleep)

    monkeypatch.setattr(wiring, "AlpacaBroker", make)
    account = (await container.portfolio.open_account("Alpaca paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(100_000), Details(NOW, "start", "t"))
    start = clock.now() - timedelta(days=4000)
    item = Instrument(UUID(int=77), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), start)
    await container.instruments.add(item, {Source.ALPACA: "ACME"})
    await container.livedata.watch(item.id)
    await month_of_days(container, item.id)
    await container.brokers.connect(account, BrokerName.ALPACA, KEYS, by=OWNER)
    made = House(container, account, item.id)
    made.exchange = exchange
    yield made


async def test_buy_and_sell_with_messages_and_after_a_lost_connection(house: House) -> None:
    trader = Trader(house.container, house.account)
    await house.price("100")
    listening = asyncio.create_task(trader.listen())
    try:
        async with asyncio.timeout(10):
            while await house.orders.blocked(house.account) or not house.exchange.sockets:
                await asyncio.sleep(0.02)
        order = await house.orders.place(house.wish(5))
        assert order.state is OrderState.ACCEPTED, order.reason
        await house.price("100")
        await house.filled(order.id)
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
    # nobody listens now
    leaving = await house.orders.place(house.wish(-5, "99.90", Purpose.EXIT))
    await house.price("100")
    for _ in range(2):
        check = await house.orders.reconcile(house.account)
        assert check.is_clean, check.findings
    assert (await house.orders.get(leaving.id)).state is OrderState.FILLED
    assert await house.container.portfolio.lots(house.account) == {}
    value = await house.container.portfolio.value(house.account)
    assert (value.cash, value.fills_without_fees) == (house.exchange.cash, 0)


async def test_the_watchdog_closes_at_alpaca_without_the_database(
    house: House, settings: Settings, clock: SimulatedClock
) -> None:
    house.exchange.held["ACME"] = D(7)
    await house.price("100")
    own = build_container(settings, clock)
    first = make_watchdog(own, Prices(own))
    await first.look()  # it remembers the account
    await first.close()
    gone = settings.model_copy(update={"database": settings.database.model_copy(update={"port": 1})})
    alone = build_container(gone, clock)
    watchdog = make_watchdog(alone, Prices(alone))
    await house.container.emergency.raise_to(house.account, Level.FLATTEN, "x", by=OWNER)
    await _copy_level(own, house.account)
    for _ in range(14):
        clock.advance(timedelta(seconds=1))
        house.exchange.quote("ACME", "99.99", "100.01", 1000)
        await watchdog.look()
    assert house.exchange.held["ACME"] == 0
    (sent,) = house.exchange.sent
    assert (sent["side"], sent["qty"], sent["limit_price"]) == ("sell", "7", "99.49")
    await watchdog.close()
    await own.close()
    await alone.close()


async def _copy_level(own: Container, account: UUID) -> None:
    watchdog = make_watchdog(own, Prices(own))
    watchdog._follow(await own.emergency.standings())


async def test_connecting_in_the_app_shows_no_keys(house: House, caplog: pytest.LogCaptureFixture) -> None:
    person = (await house.container.access.invite("olive", Role.OWNER)).user_id
    async with browser(create_app(house.container)) as owner:
        owner.cookies.set("__Host-session", await sign_in(house.container, person))
        path = f"/api/v1/brokers/{house.account}"
        with caplog.at_level(logging.DEBUG):
            for login, status in ((KEYS, 200), (KEYS | {"key": "wrong"}, 502), ({"key": "x"}, 422)):
                reply = await owner.put(path, json={"broker": "alpaca", "login": login})
                assert KEYS["secret"] not in reply.text
                assert (reply.status_code >= 400) == (status >= 400), reply.text
        assert KEYS["secret"] not in caplog.text
        for part in KEYS.values():
            assert part not in clean_text(f"a library wrote {part}")
        shown = (await owner.get(path + "/status")).json()
        assert (shown["account"]["cash"], shown["problem"]) == ("100000", "")


async def test_prices_use_the_keys_of_the_connected_account(house: House) -> None:
    box = house.container
    login = box.price_login
    assert login is not None
    assert await login.keys() == (KEYS["key"], KEYS["secret"])
    used: list[Any] = []

    async def run(source: Any) -> None:
        used.append(source)

    box.livedata.run = run  # type: ignore[method-assign]
    await live_prices(box)
    assert used == [box.price_source]
    await box.brokers.lock(house.account)
    await live_prices(box)
    assert len(used) == 1
    with pytest.raises(BrokerError, match="no login for alpaca"):
        await login.keys()


# ---- options ----


def snapshots(*rows: tuple[str, str, float | None]) -> Callable[[httpx.Request], httpx.Response]:
    found = {
        symbol: {
            "latestQuote": {"t": at, "bp": 1.05, "bs": 5, "ap": 1.15, "as": 5},
            "greeks": None if delta is None else {"delta": delta, "gamma": 0.02},
        }
        for symbol, at, delta in rows
    }
    return lambda _: httpx.Response(200, json={"snapshots": found, "next_page_token": None})


async def test_an_option_chain_with_new_contracts(house: House, clock: SimulatedClock) -> None:
    box, asked = house.container, 0
    options = box.strategies.runner._options
    fresh, old = f"{NOW:%Y-%m-%dT%H:%M:%SZ}", f"{NOW - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
    answer = snapshots(
        ("ACME260320C00100000", fresh, 0.5),
        ("ACME260320P00100000", old, None),
        ("ACME1260320C00100000", fresh, 0.5),  # changed by a split, so not 100 shares
    )

    def count(request: httpx.Request) -> httpx.Response:
        nonlocal asked
        asked += 1
        return answer(request)

    box.price_source._client = httpx.AsyncClient(transport=httpx.MockTransport(count))  # type: ignore[attr-defined]
    assert await options.quotes(house.item, clock.now()) == []  # the price of the share is not known
    clock.advance(timedelta(seconds=11))
    await house.price("100")
    call, put = sorted(await options.quotes(house.item, clock.now()), key=lambda q: q.right)
    assert (call.right, call.expiry, call.strike, call.delta) == ("C", date(2026, 3, 20), D(100), D("0.5"))
    assert (put.bid, put.ask, put.delta) == (None, None, None)
    clock.advance(timedelta(seconds=11))
    await options.quotes(house.item, clock.now())
    await options.quotes(house.item, clock.now())
    assert asked == 2
    async with box.database.transaction() as session:
        assert await session.scalar(text("select count(*) from instruments where kind = 'option'")) == 2
    await box.livedata.watch(call.instrument_id)
    async with box.database.transaction() as session:
        now = clock.now()
        await LiveRepository(session).save_price(
            LivePrice(call.instrument_id, D(1), D(2), D(1), D(1), None, now, now, None)
        )
    facts = await box.engine._parts.market.facts([call.instrument_id, house.item], clock.now())
    assert (facts[call.instrument_id].delta, facts[call.instrument_id].gamma) == (D("0.5"), D("0.02"))
    assert facts[house.item].delta is None
    clock.advance(timedelta(seconds=11))
    box.price_source._client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    )
    assert await options.quotes(house.item, clock.now()) == []
