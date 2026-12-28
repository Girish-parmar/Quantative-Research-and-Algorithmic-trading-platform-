"""An Interactive Brokers paper account in the whole application, with a stand-in for IB Gateway."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID

import pytest
from ib_async import Contract
from ibkr_gateway import ACCOUNT_NUMBER, Gateway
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
from quantdesk.apps.wiring import Container, Program, build_container
from quantdesk.brokers.adapters import ibkr
from quantdesk.brokers.adapters.ibkr import IbkrBroker
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Mode, OrderState, Purpose
from quantdesk.core.errors import BrokerError
from quantdesk.emergency.models import Level
from quantdesk.instruments.errors import InstrumentError, InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository
from quantdesk.portfolio.models import Details

LOGIN = {"account": ACCOUNT_NUMBER}


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


@pytest.fixture
async def container(
    container: Container, settings: Settings, clock: SimulatedClock
) -> AsyncIterator[Container]:
    """The program that sends orders."""
    made = build_container(settings, clock, Program.TRADER)
    yield made
    await made.close()


class House(Trading):
    gateway: Gateway

    async def price(self, middle: str) -> None:
        now, cent = self.container.clock.now(), D("0.01")
        bid, ask, many = D(middle) - cent, D(middle) + cent, D(1000)
        async with self.container.database.transaction() as session:
            await LiveRepository(session).save_price(
                LivePrice(self.item, bid, ask, many, many, None, now, now, None)
            )
        self.gateway.quote(501, str(bid), str(ask), 1000)

    async def later(self) -> None:
        """The last approval of the risk check has ended, and there are fresh prices."""
        assert isinstance(self.container.clock, SimulatedClock)
        self.container.clock.advance(timedelta(minutes=1))
        await self.price("100")

    async def until(self, ready: Callable[[], Any]) -> None:
        async with asyncio.timeout(10):
            while not await ready():
                await asyncio.sleep(0.02)


@pytest.fixture
async def house(
    container: Container, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[House]:
    gateway = Gateway(clock, {"ACME": Contract(secType="STK", conId=501, symbol="ACME", currency="USD")})

    def make(*given: Any, **named: Any) -> IbkrBroker:
        return IbkrBroker(*given, **named, make=gateway.make)

    monkeypatch.setattr(wiring, "IbkrBroker", make)
    monkeypatch.setattr(ibkr, "IB", gateway.make)
    account = (await container.portfolio.open_account("IB paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(100_000), Details(NOW, "start", "t"))
    start = clock.now() - timedelta(days=4000)
    item = Instrument(UUID(int=77), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), start)
    await container.instruments.add(item, {})
    await container.livedata.watch(item.id)
    await month_of_days(container, item.id)
    await container.portfolio.save_value(account)
    await container.brokers.connect(account, BrokerName.IBKR, LOGIN, by=OWNER)
    made = House(container, account, item.id)
    made.gateway = gateway
    yield made


async def test_the_daily_restart_in_the_middle_of_trading(house: House) -> None:
    """F07: tell somebody, connect again, compare, and only then trade."""
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        await asyncio.sleep(0.02)

    trader = Trader(house.container, house.account, sleep)
    await house.price("100")
    listening = asyncio.create_task(trader.listen())

    async def open_for_new() -> bool:
        return not await house.orders.blocked(house.account)

    async def closed_for_new() -> bool:
        return not await open_for_new()

    try:
        await house.until(open_for_new)
        first = await house.orders.place(house.wish(5))
        assert first.state is OrderState.ACCEPTED, first.reason
        house.gateway.restart()
        await house.until(closed_for_new)
        refused = await house.orders.place(house.wish(1))
        assert refused.state is OrderState.RISK_REFUSED
        # it was filled at the exchange while nobody could hear it
        house.gateway.quote(501, "99.99", "100.01", 1000)
        house.gateway.down = False
        await house.until(open_for_new)
        assert (await house.orders.get(first.id)).state is OrderState.FILLED
        await house.later()
        waiting = await house.orders.place(house.wish(3, "99.00"))
        assert waiting.state is OrderState.ACCEPTED, waiting.reason
        assert (await house.orders.cancel(waiting.id)).state in {
            OrderState.CANCEL_REQUESTED,
            OrderState.CANCELLED,
        }

        async def cancelled() -> bool:
            return (await house.orders.get(waiting.id)).state is OrderState.CANCELLED

        await house.until(cancelled)
        await house.later()
        leaving = await house.orders.place(house.wish(-5, "99.90", Purpose.EXIT))
        await house.price("100")

        async def sold() -> bool:
            return (await house.orders.get(leaving.id)).state is OrderState.FILLED

        await house.until(sold)
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
    check = await house.orders.reconcile(house.account)
    assert check.is_clean, check.findings
    value = await house.container.portfolio.value(house.account)
    assert (value.cash, value.fills_without_fees) == (house.gateway.cash, 0)
    assert pauses
    assert {seat for _, _, seat in house.gateway.addresses} == {11}


async def test_the_watchdog_has_its_own_place_and_closes_everything(
    house: House, settings: Settings, clock: SimulatedClock
) -> None:
    await house.price("100")
    await house.orders.reconcile(house.account)
    await house.orders.place(house.wish(5))
    await house.price("100")
    await house.orders.reconcile(house.account)
    await house.later()
    waiting = await house.orders.place(house.wish(3, "99.00"))
    assert waiting.state is OrderState.ACCEPTED, waiting.reason
    assert house.gateway.held[501] == 5
    own = build_container(settings, clock, Program.WATCHDOG)
    watchdog = make_watchdog(own, Prices(own))
    await house.container.emergency.raise_to(house.account, Level.FLATTEN, "x", by=OWNER)
    for _ in range(20):
        clock.advance(timedelta(seconds=1))
        await house.price("100")
        await watchdog.look()
    assert house.gateway.held[501] == 0
    assert [one.status for one in house.gateway.orders if one.client == 11] == ["Filled", "Cancelled"]
    (sold,) = [one for one in house.gateway.orders if one.client == 12]
    assert (sold.order.action, sold.order.totalQuantity, sold.order.lmtPrice) == ("SELL", D(5), D("99.50"))
    await watchdog.close()
    await own.close()


async def test_the_number_of_a_contract_is_kept(house: House, clock: SimulatedClock) -> None:
    items = house.container.instruments
    with pytest.raises(InstrumentNotFoundError):
        await items.to_symbol(house.item, Source.IBKR, clock.now())
    await house.orders.reconcile(house.account)
    await house.price("100")
    order = await house.orders.place(house.wish(5))
    assert order.state is OrderState.ACCEPTED, order.reason
    assert await items.to_symbol(house.item, Source.IBKR, clock.now()) == "501"
    await items.add_name(Source.IBKR, house.item, "501")
    with pytest.raises(InstrumentError, match="another name"):
        await items.add_name(Source.IBKR, house.item, "502")
    async with house.container.database.transaction() as session:
        count = await session.scalar(text("select count(*) from broker_symbols where source = 'ibkr'"))
    assert count == 1


async def test_connecting_in_the_app(house: House, settings: Settings, clock: SimulatedClock) -> None:
    app = build_container(settings, clock)
    person = (await app.access.invite("olive", Role.OWNER)).user_id
    async with browser(create_app(app)) as owner:
        owner.cookies.set("__Host-session", await sign_in(app, person))
        path = f"/api/v1/brokers/{house.account}"
        for number, status in ((ACCOUNT_NUMBER, 200), ("DU999", 502), ("U1234567", 422)):
            reply = await owner.put(path, json={"broker": "ibkr", "login": {"account": number}})
            assert (reply.status_code >= 400) == (status >= 400), reply.text
        shown = (await owner.get(path + "/status")).json()
        assert (shown["account"]["cash"], shown["problem"]) == ("100000", "")
        house.gateway.restart()
        assert "does not answer" in (await owner.get(path + "/status")).json()["problem"]
    seats = {seat for _, _, seat in house.gateway.addresses}
    assert not seats & {12, 13, 14}
    await app.close()


async def test_prices_and_history_come_from_the_gateway(
    house: House, settings: Settings, clock: SimulatedClock
) -> None:
    more = settings.model_copy(
        update={"live_prices": settings.live_prices.model_copy(update={"source": "ibkr"})}
    )
    box = build_container(more, clock)
    used: list[Any] = []

    async def run(source: Any) -> None:
        used.append(source.name)
        async with aclosing(source.stream([])) as events:
            await anext(events)

    box.livedata.run = run  # type: ignore[method-assign]
    await live_prices(box)
    assert (used, house.gateway.addresses[-1][2]) == (["ibkr"], 13)
    asked: list[Any] = []

    async def history(*given: Any, **named: Any) -> list[Any]:
        asked.append((given, named))
        return []

    first = await box.gateway.reach(15)
    first.disconnect()
    for _ in range(2):
        ib = box.gateway._ib
        if ib is not None:
            ib.reqHistoricalDataAsync = history  # type: ignore[method-assign,assignment]
            await box.gateway.reqHistoricalDataAsync(Contract(conId=501), "x", timeout=0)
        else:
            box.gateway._ib = await box.gateway.reach(14)
    assert asked == [((Contract(conId=501), "x"), {"timeout": 0})]
    await box.brokers.lock(house.account)
    with pytest.raises(BrokerError, match="no login for ibkr"):
        await box.gateway.reach()
    await box.close()
    assert not [one for one in house.gateway.sessions if one.clientId == 14]
