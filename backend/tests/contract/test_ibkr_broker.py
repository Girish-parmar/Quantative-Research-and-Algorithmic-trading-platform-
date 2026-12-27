"""Interactive Brokers against the contract, below the real library, and what is special about it."""

import asyncio
import copy
import os
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from broker_contract import (
    ACCOUNT,
    ACME,
    EXPIRY,
    HIGH,
    LOW,
    NOW,
    START,
    Bench,
    BrokerContract,
    Names,
    order,
)
from ib_async import Contract, Order
from ibkr_gateway import ACCOUNT_NUMBER, Gateway

from quantdesk.brokers.adapters.ibkr import IbkrBroker, paper_gateway
from quantdesk.brokers.errors import (
    BrokerDownError,
    BrokerLoginError,
    BrokerRejectedError,
    ConnectionSettingsError,
)
from quantdesk.brokers.models import BrokerOrder, BrokerUpdate
from quantdesk.core.clock import SimulatedClock, SystemClock
from quantdesk.core.domain import OrderState, Side
from quantdesk.core.errors import AppError
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind

LOGIN = {"account": ACCOUNT_NUMBER}
GATEWAY = "127.0.0.1:4002"


def _call(number: int, item: Instrument) -> Contract:
    return Contract(
        secType="OPT", conId=number, symbol="ACME", localSymbol=item.symbol, currency="USD", multiplier="100",
        strike=float(item.strike or 0), right="C", lastTradeDateOrContractMonth=f"{EXPIRY:%Y%m%d}",
    )  # fmt: skip


KNOWN = {
    "ACME": Contract(secType="STK", conId=501, symbol="ACME", localSymbol="ACME", currency="USD"),
    "OTHR": Contract(secType="STK", conId=502, symbol="OTHR", localSymbol="OTHR", currency="USD"),
    LOW.symbol: _call(503, LOW),
    HIGH.symbol: _call(504, HIGH),
}
FUTURE = Instrument(
    UUID(int=15), Kind.FUTURE, "/MESH6", "CME", "USD", D(5), D("0.25"), START, expiry=EXPIRY
)  # fmt: skip


class Book(Names):
    """At the beginning no number of theirs is known."""

    def __init__(self) -> None:
        self.numbers: dict[UUID, str] = {}
        self.learned: list[tuple[UUID, str]] = []

    async def get(self, instrument_id: UUID) -> Instrument:
        return FUTURE if instrument_id == FUTURE.id else await super().get(instrument_id)

    async def symbol(self, instrument_id: UUID) -> str:
        if instrument_id not in self.numbers:
            raise InstrumentNotFoundError("no number yet")
        return self.numbers[instrument_id]

    async def find(self, symbol: str) -> Instrument | None:
        found = next((key for key, number in self.numbers.items() if number == symbol), None)
        return None if found is None else await self.get(found)

    async def learn(self, instrument_id: UUID, number: str) -> None:
        self.learned.append((instrument_id, number))
        self.numbers[instrument_id] = number


class IbkrBench(Bench):
    def __init__(self) -> None:
        self.clock = SimulatedClock(NOW)
        self.gateway = Gateway(self.clock, copy.deepcopy(KNOWN))
        self.book = Book()
        self.broker: IbkrBroker = self.make()

    def make(self, client_id: int = 11, **changes: Any) -> IbkrBroker:
        given: dict[str, Any] = {"address": GATEWAY, "learn": self.book.learn, "make": self.gateway.make}
        return IbkrBroker(ACCOUNT, LOGIN, self.clock, self.book, client_id=client_id, **(given | changes))

    async def quote(self, item: Instrument, bid: str, ask: str, size: int = 1_000) -> None:
        self.gateway.quote(KNOWN[item.symbol].conId, bid, ask, size)

    async def lose_next_reply(self) -> None:
        self.gateway.lose_reply = True

    async def reject_next(self, reason: str) -> None:
        self.gateway.refuse = "Cancelled", 201, f"Order rejected - Reason: {reason}"

    async def go_down(self) -> None:
        self.gateway.restart()

    async def come_back(self) -> None:
        self.gateway.down = False


@pytest.fixture
async def bench() -> AsyncIterator[IbkrBench]:
    made = IbkrBench()
    yield made
    await made.broker.close()


class TestIbkr(BrokerContract):
    pass


# ---- only paper ----


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1:4001", "127.0.0.1:7496", "127.0.0.1:4003", "127.0.0.1", ":4002", "", "a b:4002",
     "x:4002:4001",
     "http://x:4002", "127.0.0.1:04002"],
)  # fmt: skip
def test_every_other_port_is_refused(address: str) -> None:
    with pytest.raises(ConnectionSettingsError, match="Only the paper ports"):
        IbkrBroker(ACCOUNT, LOGIN, SystemClock(), Book(), address=address, client_id=1)
    assert paper_gateway("localhost:7497") == ("localhost", 7497)


@pytest.mark.parametrize(
    "login", [{}, {"account": "U1234567"}, {"account": "DUX"}, LOGIN | {"password": "x"}]
)
def test_only_the_number_of_a_paper_account(login: dict[str, str]) -> None:
    with pytest.raises(ConnectionSettingsError, match="begins with DU"):
        IbkrBroker(ACCOUNT, login, SystemClock(), Book(), address=GATEWAY, client_id=1)


@pytest.mark.parametrize("accounts", [["U1234567"], ["DU7654321"], [ACCOUNT_NUMBER, "U1234567"]])
async def test_a_live_login_on_a_paper_port(bench: IbkrBench, accounts: list[str]) -> None:
    bench.gateway.accounts = accounts
    one = order((ACME, 1), limit="99")
    for ask in (
        bench.broker.account(ACCOUNT),
        bench.broker.submit(one, one.id),
        bench.broker.cancel_all(ACCOUNT),
    ):
        with pytest.raises(BrokerLoginError, match="not logged in to this paper account"):
            await ask
    assert (bench.gateway.orders, bench.gateway.sessions) == ([], [])


async def test_the_client_id_0_is_never_used(bench: IbkrBench) -> None:
    with pytest.raises(ValueError, match="by hand"):
        bench.make(client_id=0)


# ---- what is sent ----


async def test_the_exact_form_of_an_order(bench: IbkrBench) -> None:
    one, two = order((ACME, 10), limit="99.50"), order((LOW, -4), (HIGH, 8), limit="-1.25")
    for item in (one, two):
        await bench.broker.submit(item, item.id)
    share, credit = bench.gateway.orders
    assert (share.contract.conId, share.contract.exchange, share.contract.secType) == (501, "SMART", "")
    sent = share.order
    assert (sent.action, sent.totalQuantity, sent.orderType, sent.lmtPrice, sent.tif) == (
        "BUY", D(10), "LMT", D("99.50"), "DAY",
    )  # fmt: skip
    assert (sent.orderRef, sent.account, sent.outsideRth, sent.clientId) == (
        one.id,
        ACCOUNT_NUMBER,
        False,
        11,
    )
    assert (credit.order.action, credit.order.totalQuantity, credit.order.lmtPrice) == (
        "BUY",
        D(4),
        D("-1.25"),
    )
    assert [(tag.tag, tag.value) for tag in credit.order.smartComboRoutingParams] == [("NonGuaranteed", "0")]
    assert (credit.contract.secType, credit.contract.symbol) == ("BAG", "ACME")
    assert [(leg.conId, leg.action, leg.ratio, leg.exchange) for leg in credit.contract.comboLegs] == [
        (503, "SELL", 1, "SMART"), (504, "BUY", 2, "SMART"),
    ]  # fmt: skip
    found = await bench.broker.find(two.id)
    assert found is not None
    assert [(leg.instrument_id, leg.side, leg.quantity) for leg in found.legs] == [
        (LOW.id, Side.SELL, D(4)), (HIGH.id, Side.BUY, D(8)),
    ]  # fmt: skip
    assert bench.book.learned == [(ACME.id, "501"), (LOW.id, "503"), (HIGH.id, "504")]
    assert bench.gateway.lookups == 3


async def test_a_future_and_unclear_contracts(bench: IbkrBench) -> None:
    known, one = bench.gateway.known, order((FUTURE, 1), limit="5000")
    future = Contract(
        secType="FUT", conId=600, symbol="MES", localSymbol="MESH6", currency="USD", multiplier="5",
    )  # fmt: skip
    for wrong in (None, {"multiplier": "50"}, {"currency": "EUR"}):
        if wrong:
            known["x"] = copy.copy(future)
            for name, value in wrong.items():
                setattr(known["x"], name, value)
        with pytest.raises(BrokerRejectedError, match="exactly one contract"):
            await bench.broker.submit(one, one.id)
    known["x"], known["y"] = future, copy.copy(future)
    known["y"].conId = 601
    with pytest.raises(BrokerRejectedError, match="exactly one contract"):
        await bench.broker.submit(one, one.id)
    assert bench.gateway.orders == []
    del known["y"]
    await bench.broker.submit(one, one.id)
    assert (bench.gateway.orders[0].contract.conId, bench.gateway.orders[0].contract.exchange) == (600, "CME")


async def test_what_is_not_combined(bench: IbkrBench) -> None:
    mixed = order((ACME, 100), (LOW, -1))
    with pytest.raises(BrokerRejectedError, match="Only options"):
        await bench.broker.submit(mixed, mixed.id)
    with pytest.raises(BrokerRejectedError):
        await bench.broker.replace("x", D(1))


async def test_a_refusal_that_could_come_to_life(bench: IbkrBench) -> None:
    bench.gateway.refuse = "Inactive", 399, "a warning"
    one = order((ACME, 10), limit="99")
    stopped: list[int] = []

    def stop(orderId: int, orderCancel: object = None) -> None:
        stopped.append(orderId)

    await bench.broker.account(ACCOUNT)
    bench.gateway.sessions[0].cancelOrder = stop  # type: ignore[method-assign]
    with pytest.raises(BrokerRejectedError):
        await bench.broker.submit(one, one.id)
    assert stopped == [bench.gateway.orders[0].number]


async def test_while_the_exchange_is_closed(bench: IbkrBench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quantdesk.brokers.adapters.ibkr._ANSWER_SECONDS", 0.05)
    bench.gateway.first_status = "PendingSubmit"
    one, two = order((ACME, 10), limit="99"), order((ACME, 10), limit="99")
    assert (await bench.broker.submit(one, one.id)).state is OrderState.ACCEPTED
    bench.gateway.sessions[0]._later = lambda _: None  # type: ignore[method-assign,assignment]
    with pytest.raises(BrokerDownError, match="did not say"):
        await bench.broker.submit(two, two.id)
    assert await bench.broker.find(two.id) is not None


async def test_a_warning_is_no_refusal(bench: IbkrBench) -> None:
    one = order((ACME, 10), limit="99")
    await bench.broker.submit(one, one.id)
    bench.gateway.error(399, "Order message: the exchange opens later", bench.gateway.orders[0].number)
    found = await bench.broker.find(one.id)
    assert found is not None
    assert found.is_open


# ---- programs next to each other ----


async def test_the_watchdog_sees_and_stops_the_orders_of_the_trader(bench: IbkrBench) -> None:
    watchdog = bench.make(client_id=12)
    one = order((ACME, 10), limit="99")
    await bench.broker.submit(one, one.id)
    assert [item.client_order_id for item in await watchdog.open_orders(ACCOUNT)] == [one.id]
    with pytest.raises(BrokerRejectedError, match="Only the program that sent"):
        await watchdog.cancel(one.id)
    await watchdog.cancel_all(ACCOUNT)
    found = await bench.broker.find(one.id)
    assert found is not None
    assert found.state is OrderState.CANCELLED
    with pytest.raises(BrokerDownError, match="Another program"):  # the same number twice is refused
        await bench.make(client_id=12).account(ACCOUNT)
    await watchdog.close()


async def test_the_same_order_twice_at_the_same_moment(
    bench: IbkrBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They would take both, so the second one has to wait and look."""
    find = bench.broker.find

    async def slowly(name: str) -> BrokerOrder | None:
        found = await find(name)
        await asyncio.sleep(0.01)
        return found

    monkeypatch.setattr(bench.broker, "find", slowly)
    await bench.quote(ACME, "100", "101")
    one = order((ACME, 10), limit="99")
    await bench.broker.account(ACCOUNT)
    first, second = await asyncio.gather(*(bench.broker.submit(one, one.id) for _ in range(2)))
    assert first == second
    assert len(bench.gateway.orders) == 1


async def test_what_a_person_did_by_hand_is_shown(bench: IbkrBench) -> None:
    box = bench.gateway
    box.known["ZZZ"] = Contract(secType="STK", conId=900, symbol="ZZZ", localSymbol="ZZZ", currency="USD")
    by_hand = Order(action="SELL", totalQuantity=D(3), orderType="MKT", account=ACCOUNT_NUMBER)
    row = box.add(0, 0, box.known["ZZZ"], by_hand)
    (found,) = await bench.broker.open_orders(ACCOUNT)
    assert (found.client_order_id, found.legs[0].side, found.limit_price) == ("ib-7001", Side.SELL, None)
    box.prices[900] = D(5), D(6), 100
    row.order.lmtPrice = D(5)
    box.fill(row, D(3))
    box.sessions[0].values()  # their account messages come every few minutes
    (held,) = await bench.broker.positions(ACCOUNT)
    assert (held.instrument_id, held.symbol, held.quantity, held.price) == (None, "ZZZ", D(-3), D("5.5"))
    box.shows_prices = False
    box.sessions[0].values()
    (held,) = await bench.broker.positions(ACCOUNT)
    assert held.price is None
    (fill,) = await bench.broker.fills(ACCOUNT, NOW)
    assert (fill.client_order_id, fill.fees) == ("ib-7001", D("0.35"))


# ---- trades ----


async def test_fees_that_come_later_and_a_correction(bench: IbkrBench) -> None:
    box = bench.gateway
    box.fees = False
    await bench.quote(ACME, "100", "101")
    one = order((ACME, 10), limit="101")
    await bench.broker.submit(one, one.id)
    await bench.quote(ACME, "100", "101")
    first, bought = await bench.messages(2)
    assert (first.fill, bought.fill and bought.fill.fees) == (None, None)
    contract, done, _ = box.trades[0]
    box.trades[0] = contract, done, D("1.20")
    (fill,) = await bench.broker.fills(ACCOUNT, NOW)
    assert (fill.fees, fill.broker_fill_id) == (D("1.20"), bought.fill and bought.fill.broker_fill_id)
    better = copy.copy(done)
    better.execId, better.price = done.execId[:-2] + "02", D("100.50")
    box.trades.append((contract, better, D("1.20")))
    (again,) = await bench.broker.fills(ACCOUNT, NOW)
    assert (again.price, again.broker_fill_id) == (D("100.50"), fill.broker_fill_id)


async def test_live_messages(bench: IbkrBench) -> None:
    await bench.quote(ACME, "100", "101", 4)
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    waiting = asyncio.ensure_future(anext(updates))
    await asyncio.sleep(0)
    one = order((ACME, 8), limit="101")
    await bench.broker.submit(one, one.id)
    found: list[BrokerUpdate | None] = [await waiting]
    await bench.quote(ACME, "100", "101", 4)
    await bench.quote(ACME, "100", "101", 4)
    async with asyncio.timeout(2):
        while sum(1 for u in found if u and u.fill and u.fill.fees) < 2:
            found.append(await anext(updates))
    seen = [u for u in found if u is not None]
    assert len({u.event_id for u in seen}) == len(seen)
    assert seen[-1].order.state is OrderState.FILLED
    assert {u.fill.broker_fill_id for u in seen if u.fill} == {
        f.broker_fill_id for f in await bench.broker.fills(ACCOUNT, NOW)
    }
    await updates.aclose()


# ---- the daily restart and the weekly login ----


async def test_the_daily_restart(bench: IbkrBench) -> None:
    one = order((ACME, 10), limit="99")
    await bench.broker.submit(one, one.id)
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    assert (await anext(updates)) is not None
    bench.gateway.restart()
    with pytest.raises(BrokerDownError, match="was lost"):
        await anext(updates)
    with pytest.raises(BrokerDownError) as caught:
        await anext(bench.broker.updates(ACCOUNT))
    assert "restarts once a day" in caught.value.action
    bench.clock.advance(timedelta(minutes=4))
    bench.gateway.down = False
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    await updates.aclose()
    await bench.broker.cancel(one.id)  # the same number of the program still owns it
    assert await bench.broker.open_orders(ACCOUNT) == []
    assert {address[2] for address in bench.gateway.addresses} == {11}


async def test_the_weekly_login(bench: IbkrBench) -> None:
    bench.gateway.restart()
    for minutes, kind in (
        (0, BrokerDownError),
        (9, BrokerDownError),
        (2, BrokerLoginError),
        (60, BrokerLoginError),
    ):
        bench.clock.advance(timedelta(minutes=minutes))
        with pytest.raises(kind) as caught:
            await bench.broker.find("qd-1")
    assert isinstance(caught.value, AppError)
    assert "log in" in caught.value.action
    bench.gateway.down = False
    assert await bench.broker.find("qd-1") is None
    bench.gateway.restart()
    with pytest.raises(BrokerDownError):  # the time begins again
        await bench.broker.find("qd-1")


async def test_the_gateway_runs_but_has_no_connection(bench: IbkrBench) -> None:
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    waiting = asyncio.ensure_future(anext(updates))
    await asyncio.sleep(0.01)
    bench.gateway.error(1100, "Connectivity between IB and the TWS has been lost.")
    with pytest.raises(BrokerDownError, match="lost its connection"):
        await waiting
    one = order((ACME, 1), limit="99")
    with pytest.raises(BrokerDownError):
        await bench.broker.submit(one, one.id)
    assert bench.gateway.orders == []
    bench.gateway.error(1102, "restored")
    assert await bench.broker.positions(ACCOUNT) == []
    bench.gateway.error(2104, "Market data farm connection is OK")
    assert await bench.broker.positions(ACCOUNT) == []


async def test_a_gateway_that_hangs(bench: IbkrBench, monkeypatch: pytest.MonkeyPatch) -> None:
    await bench.broker.account(ACCOUNT)
    monkeypatch.setattr("quantdesk.brokers.adapters.ibkr._SECONDS", 0.05)
    bench.gateway.silent = True
    with pytest.raises(BrokerDownError, match="does not answer"):
        await bench.broker.positions(ACCOUNT)
    assert bench.gateway.sessions == []
    with pytest.raises(BrokerDownError):
        await bench.broker.positions(ACCOUNT)


@pytest.mark.parametrize(
    "values", [{"accountReady": "false"}, {"NetLiquidation": "NaN"}, {"TotalCashValue": ""}]
)
async def test_numbers_that_cannot_be_used(bench: IbkrBench, values: dict[str, str]) -> None:
    bench.gateway.values = values
    with pytest.raises(BrokerDownError):
        await bench.broker.account(ACCOUNT)


async def test_strange_orders_are_not_guessed(bench: IbkrBench) -> None:
    one = order((ACME, 10), limit="99")
    await bench.broker.submit(one, one.id)
    row = bench.gateway.orders[0]
    row.order.action = "SWAP"
    with pytest.raises(BrokerDownError, match="cannot be read"):
        await bench.make(client_id=12).open_orders(ACCOUNT)
    row.order.action, row.status = "BUY", "Filled"
    row.filled = D(0)
    found = await bench.broker.find(one.id)
    assert found is not None
    assert found.filled == (D(10),)


async def test_trades_without_their_order(bench: IbkrBench) -> None:
    await bench.quote(ACME, "100", "101")
    one = order((ACME, 10), limit="101")
    await bench.broker.submit(one, one.id)
    await bench.quote(ACME, "100", "101")
    bench.gateway.orders.clear()
    with pytest.raises(BrokerDownError, match="but not the order"):
        await bench.make(client_id=12).find(one.id)


# ---- your own paper account, only if you want ----


@pytest.mark.skipif(
    not (os.environ.get("IBKR_PAPER_ACCOUNT") and os.environ.get("IBKR_PAPER_GATEWAY")),
    reason="optional: needs IB Gateway with your own paper account",
)
async def test_with_your_paper_account() -> None:
    """One share, far below the market, and cancelled at once."""
    login, address = {"account": os.environ["IBKR_PAPER_ACCOUNT"]}, os.environ["IBKR_PAPER_GATEWAY"]

    class Ford(Book):
        async def get(self, instrument_id: UUID) -> Instrument:
            return Instrument(ACME.id, Kind.SHARE, "F", "NYSE", "USD", D(1), D("0.01"), START)

    broker = IbkrBroker(ACCOUNT, login, SystemClock(), Ford(), address=address, client_id=99)
    try:
        assert (await broker.account(ACCOUNT)).currency == "USD"
        assert await broker.find(f"qd-{uuid4().hex}") is None
        one = order((ACME, 1), limit="1.00")
        sent = await broker.submit(one, one.id)
        assert (await broker.submit(one, one.id)).broker_order_id == sent.broker_order_id
        await broker.cancel(one.id)
    finally:
        await broker.close()
