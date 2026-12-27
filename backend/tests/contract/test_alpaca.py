"""Alpaca against the contract, with messages in the documented format, and what is special about it."""

import json
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import websockets
from alpaca_exchange import KEYS, Exchange
from broker_contract import ACCOUNT, ACME, HIGH, LOW, NOW, Bench, BrokerContract, Names, order

from quantdesk.brokers.adapters.alpaca import PAPER, AlpacaBroker, paper_only
from quantdesk.brokers.errors import (
    BrokerDownError,
    BrokerLoginError,
    BrokerRejectedError,
    ConnectionSettingsError,
)
from quantdesk.core.clock import SimulatedClock, SystemClock
from quantdesk.core.domain import OrderState, Side
from quantdesk.core.errors import BrokerError
from quantdesk.instruments.models import Instrument, Kind


class AlpacaBench(Bench):
    def __init__(self) -> None:
        self.clock = SimulatedClock(NOW)
        self.exchange = Exchange(self.clock)
        self.waited: list[float] = []
        self.broker: AlpacaBroker = AlpacaBroker(
            ACCOUNT, KEYS, self.clock, Names(),
            client=self.exchange.client, connect=self.exchange.connect, sleep=self.sleep,
        )  # fmt: skip

    async def sleep(self, seconds: float) -> None:
        self.waited.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))

    async def quote(self, item: Instrument, bid: str, ask: str, size: int = 1_000) -> None:
        self.exchange.quote(item.symbol, bid, ask, size)

    async def lose_next_reply(self) -> None:
        self.exchange.lose_reply = True

    async def reject_next(self, reason: str) -> None:
        self.exchange.refuse = reason

    async def go_down(self) -> None:
        self.exchange.down = True

    async def come_back(self) -> None:
        self.exchange.down = False


@pytest.fixture
async def bench() -> AsyncIterator[AlpacaBench]:
    made = AlpacaBench()
    yield made
    await made.broker.close()


class TestAlpaca(BrokerContract):
    pass


# ---- only paper ----


@pytest.mark.parametrize(
    "address",
    [
        "https://api.alpaca.markets",
        "http://paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets.example.com",
        "https://paper-api.alpaca.markets@api.alpaca.markets",
        "https://paper-api.alpaca.markets:444",
        "https://paper-api.alpaca.markets/live",
        "",
    ],
)
def test_every_other_address_is_refused(address: str) -> None:
    with pytest.raises(ConnectionSettingsError, match="Only the paper address"):
        AlpacaBroker(ACCOUNT, KEYS, SystemClock(), Names(), address=address)
    assert paper_only(PAPER + "/") == PAPER


@pytest.mark.parametrize("login", [{}, {"key": "a"}, {"key": " ", "secret": "b"}, KEYS | {"url": "x"}])
def test_a_login_with_missing_or_extra_parts(login: dict[str, str]) -> None:
    with pytest.raises(ConnectionSettingsError, match="a key and a secret"):
        AlpacaBroker(ACCOUNT, login, SystemClock(), Names())


# ---- what is sent ----


async def test_the_exact_form_of_an_order(bench: AlpacaBench) -> None:
    share = order((ACME, 10), limit="99.50")
    await bench.broker.submit(share, share.id)
    assert bench.exchange.sent[-1] == {
        "client_order_id": share.id, "type": "limit", "time_in_force": "day", "limit_price": "99.50",
        "symbol": "ACME", "side": "buy", "qty": "10",
    }  # fmt: skip
    credit = order((LOW, -4), (HIGH, 8), limit="-1.25")
    await bench.broker.submit(credit, credit.id)
    assert bench.exchange.sent[-1] == {
        "client_order_id": credit.id, "type": "limit", "time_in_force": "day", "limit_price": "-1.25",
        "order_class": "mleg", "qty": "4",
        "legs": [
            {"symbol": LOW.symbol, "side": "sell", "position_intent": "sell_to_open", "ratio_qty": "1"},
            {"symbol": HIGH.symbol, "side": "buy", "position_intent": "buy_to_open", "ratio_qty": "2"},
        ],
    }  # fmt: skip
    found = await bench.broker.find(credit.id)
    assert found is not None
    assert [(leg.instrument_id, leg.side, leg.quantity) for leg in found.legs] == [
        (LOW.id, Side.SELL, D(4)), (HIGH.id, Side.BUY, D(8)),
    ]  # fmt: skip


async def test_what_this_account_may_not_do(bench: AlpacaBench) -> None:
    mixed = order((ACME, 100), (LOW, -1))
    with pytest.raises(BrokerRejectedError, match="only options"):
        await bench.broker.submit(mixed, mixed.id)
    for level, kinds, legs in ((3, True, 4), (2, True, 1), (1, False, 1)):
        bench.exchange.level = level
        bench.clock.advance(timedelta(minutes=2))
        can = await bench.broker.capabilities(ACCOUNT)
        assert (Kind.OPTION in can.kinds, can.most_legs, can.can_replace) == (kinds, legs, False)
        assert Kind.FUTURE not in can.kinds
    with pytest.raises(BrokerRejectedError):
        await bench.broker.replace("x", D(1))
    assert bench.exchange.sent == []


async def test_reducing_an_option_closes_it(bench: AlpacaBench) -> None:
    bench.exchange.held[LOW.symbol] = D(-3)
    bench.exchange.quote(LOW.symbol, "1", "1.1", 5)
    for _ in range(2):  # the same ID again changes nothing
        await bench.broker.reduce_position(ACCOUNT, LOW.id, D(9), D("0.90"), "qd-x1")
    (sent,) = bench.exchange.sent
    assert (sent["side"], sent["qty"], sent["position_intent"]) == ("buy", "3", "buy_to_close")


# ---- answers ----


async def test_answers_that_are_no_answers(bench: AlpacaBench) -> None:
    async def refused(reply: httpx.Response, error: type[Exception], text: str = "Alpaca") -> None:
        bench.clock.advance(timedelta(minutes=5))
        bench.exchange.answer = lambda _: reply
        with pytest.raises(error, match=text):
            await bench.broker.find("qd-1")

    for status, content in (
        (500, b""), (404, b"<html>"), (404, b'{"no": "message"}'), (422, b'{"message": "?"}'),
        (200, b"[]"), (200, b"{}"), (200, b'{"id": "x"}'), (200, b'"text"'), (200, b"{"),
    ):  # fmt: skip
        await refused(httpx.Response(status, content=content), BrokerDownError)
    for status in (401, 403):
        await refused(httpx.Response(status, json={"message": "forbidden."}), BrokerLoginError)
    await refused(httpx.Response(429, json={"message": "x"}), BrokerError, "too many")
    bench.exchange.answer = lambda _: httpx.Response(200, json={"cash": "1"})
    with pytest.raises(BrokerDownError, match="cannot be read"):
        await bench.broker.account(ACCOUNT)


async def test_a_strange_order_is_not_guessed(bench: AlpacaBench) -> None:
    row = bench.exchange.order(symbol="ACME", side="buy", qty="5", limit_price="9")
    for change in (
        {"status": "surprise"},
        {"filled_qty": "NaN"},
        {"side": "swap"},
        {"updated_at": "2026-01-01"},
    ):
        saved = dict(row)
        row.update(change)
        with pytest.raises(BrokerDownError, match="cannot be read"):
            await bench.broker.open_orders(ACCOUNT)
        row.update(saved)
    assert len(await bench.broker.open_orders(ACCOUNT)) == 1


async def test_what_a_person_did_by_hand_is_shown(bench: AlpacaBench) -> None:
    exchange = bench.exchange
    exchange.quote("ZZZ", "5", "6", 100)
    exchange.order(symbol="ZZZ", side="sell_short", type="market", qty="3")
    exchange.order(symbol="ACME", side="buy", type="market", notional="500")
    first, second = await bench.broker.open_orders(ACCOUNT)
    assert (first.legs[0].side, first.limit_price) == (Side.SELL, None)
    assert first.legs[0].instrument_id != second.legs[0].instrument_id == ACME.id
    exchange.held["ZZZ"] = D(-3)
    (held,) = await bench.broker.positions(ACCOUNT)
    assert (held.instrument_id, held.symbol, held.quantity) == (None, "ZZZ", D(-3))
    exchange.orders[0]["limit_price"] = "5"
    exchange.fill(exchange.orders[0], D(3))
    (fill,) = await bench.broker.fills(ACCOUNT, NOW)
    assert fill.client_order_id == exchange.orders[0]["client_order_id"]
    exchange.orders.clear()
    again = AlpacaBroker(ACCOUNT, KEYS, bench.clock, Names(), client=exchange.client)
    (fill,) = await again.fills(ACCOUNT, NOW)
    assert fill.client_order_id.startswith("unknown-")


async def test_an_account_that_may_not_trade(bench: AlpacaBench) -> None:
    bench.exchange.flags = {"trade_suspended_by_user": True, "status": "ACCOUNT_UPDATED"}
    found = await bench.broker.account(ACCOUNT)
    assert (found.trading_blocked, found.reason) == (True, "trade_suspended_by_user, status ACCOUNT_UPDATED")


async def test_long_lists_are_read_to_the_end(bench: AlpacaBench) -> None:
    exchange = bench.exchange
    exchange.quote("ACME", "1", "1", 10_000)
    for _ in range(501):
        exchange.order(symbol="ACME", side="buy", qty="2", limit_price="0.5")
    for one in exchange.orders[:230]:
        exchange.fill(one, D(1))
    assert len(await bench.broker.open_orders(ACCOUNT)) == 501
    fills = await AlpacaBroker(ACCOUNT, KEYS, bench.clock, Names(), client=exchange.client).fills(
        ACCOUNT, NOW
    )
    assert len({fill.broker_fill_id for fill in fills}) == 230
    assert not any(fill.client_order_id.startswith("unknown") for fill in fills)
    exchange.answer = lambda _: httpx.Response(200, json=[dict(exchange.orders[0])] * 500)
    with pytest.raises(BrokerDownError, match="keeps sending"):
        await bench.broker.open_orders(ACCOUNT)


async def test_one_order_that_cannot_be_cancelled(bench: AlpacaBench) -> None:
    exchange = bench.exchange
    first, second = (exchange.order(symbol="ACME", side="buy", qty="2", limit_price="1") for _ in range(2))

    def stubborn(request: httpx.Request) -> httpx.Response | None:
        if request.method == "DELETE" and request.url.path.endswith(first["id"]):
            return httpx.Response(422, json={"message": "The order status is not cancelable."})
        return None

    exchange.answer = stubborn
    with pytest.raises(BrokerRejectedError, match="not cancelable"):
        await bench.broker.cancel_all(ACCOUNT)
    assert second["status"] == "canceled"
    exchange.answer = lambda r: exchange.fill(first, D(2)) if r.method == "DELETE" else None
    exchange.quote("ACME", "5", "5", 1)
    await bench.broker.cancel(first["client_order_id"])  # it was filled a moment before


async def test_the_same_id_twice_is_one_order(bench: AlpacaBench) -> None:
    one = order((ACME, 10), limit="99.50")
    first = await bench.broker.submit(one, one.id)
    assert await bench.broker.submit(one, one.id) == first
    assert (len(bench.exchange.sent), len(bench.exchange.orders)) == (2, 1)
    bench.exchange.refuse = "insufficient buying power"
    other = order((ACME, 10), limit="99.50")
    with pytest.raises(BrokerRejectedError, match="insufficient buying power"):
        await bench.broker.submit(other, other.id)


# ---- messages ----


async def test_parts_of_one_order_are_told_once(bench: AlpacaBench) -> None:
    await bench.quote(ACME, "100", "101", 4)
    one = order((ACME, 10), limit="101")
    await bench.broker.submit(one, one.id)
    for _ in range(3):
        await bench.quote(ACME, "100", "101", 4)
    updates = bench.broker.updates(ACCOUNT)
    fills = []
    for _ in range(7):  # ready, new, and three messages about trades: the first already finds all
        update = await anext(updates)
        if update is not None and update.fill is not None:
            fills.append(update.fill)
    assert [fill.quantity for fill in fills] == [D(4), D(4), D(2)]
    assert len({fill.broker_fill_id for fill in fills}) == 3


async def listen(bench: AlpacaBench, count: int) -> list[Any]:
    return await bench.messages(count)


async def test_the_same_trade_has_one_id_everywhere(bench: AlpacaBench) -> None:
    await bench.quote(LOW, "3.00", "3.10", 50)
    await bench.quote(HIGH, "1.00", "1.10", 50)
    spread = order((LOW, 2), (HIGH, -2), limit="2.10")
    await bench.broker.submit(spread, spread.id)
    await bench.quote(LOW, "3.00", "3.10", 50)
    bench.exchange.late_trades = 3  # the list is behind the message
    new, one, two = await listen(bench, 3)
    assert (new.fill, new.order.state) == (None, OrderState.ACCEPTED)
    fills = await bench.broker.fills(ACCOUNT, NOW)
    assert [one.fill, two.fill] == fills
    assert {fill.client_order_id for fill in fills} == {spread.id}
    assert {fill.fees for fill in fills} == {D(0)}
    assert bench.waited == [0.0, 0.5, 1.0]


async def test_a_trade_that_is_not_in_the_list_yet(bench: AlpacaBench) -> None:
    await bench.quote(ACME, "100", "101")
    one = order((ACME, 10), limit="101")
    await bench.broker.submit(one, one.id)
    await bench.quote(ACME, "100", "101")
    bench.exchange.late_trades = 99
    _, late = await listen(bench, 2)
    assert (late.order.state, late.fill) == (OrderState.FILLED, None)


async def test_the_end_of_a_connection_is_an_error(bench: AlpacaBench) -> None:
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    bench.exchange.sockets[0].waiting.put_nowait({"stream": "listening", "data": {"streams": []}})
    bench.exchange.sockets[0].waiting.put_nowait(None)
    with pytest.raises(BrokerDownError, match="was lost"):
        await anext(updates)
    updates = bench.broker.updates(ACCOUNT)
    assert await anext(updates) is None
    bench.exchange.sockets[0].waiting.put_nowait({"action": "error", "data": {"error_message": "slow"}})
    with pytest.raises(BrokerDownError, match="ended the connection"):
        await anext(updates)


async def test_wrong_keys_are_said_clearly(bench: AlpacaBench) -> None:
    broker = AlpacaBroker(
        ACCOUNT, KEYS | {"key": "other"}, bench.clock, Names(),
        client=bench.exchange.client, connect=bench.exchange.connect,
    )  # fmt: skip
    with pytest.raises(BrokerLoginError):
        await broker.account(ACCOUNT)
    with pytest.raises(BrokerLoginError):
        await anext(broker.updates(ACCOUNT))


async def test_over_a_real_connection(bench: AlpacaBench) -> None:
    """With the real library and binary messages, on this computer only."""
    row = bench.exchange.order(symbol="ACME", side="buy", qty="5", limit_price="9")

    async def serve(socket: websockets.ServerConnection) -> None:
        assert json.loads(await socket.recv())["action"] == "auth"
        await socket.send(b'{"stream":"authorization","data":{"status":"authorized"}}')
        assert json.loads(await socket.recv())["data"] == {"streams": ["trade_updates"]}
        await socket.send(b'{"stream":"listening","data":{"streams":["trade_updates"]}}')
        await socket.send(
            json.dumps({"stream": "trade_updates", "data": {"event": "new", "order": row}}).encode()
        )

    async with websockets.serve(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        broker = AlpacaBroker(
            ACCOUNT, KEYS, bench.clock, Names(), client=bench.exchange.client,
            connect=lambda _: websockets.connect(f"ws://127.0.0.1:{port}", proxy=None),
        )  # fmt: skip
        updates = broker.updates(ACCOUNT)
        assert await anext(updates) is None
        update = await anext(updates)
        assert update is not None
        assert update.order.client_order_id == row["client_order_id"]
        with pytest.raises((BrokerDownError, StopAsyncIteration)):
            await anext(updates)


# ---- your own paper account, only if you want ----


@pytest.mark.skipif(
    not (os.environ.get("ALPACA_PAPER_KEY") and os.environ.get("ALPACA_PAPER_SECRET")),
    reason="optional: needs the keys of your own paper account",
)
async def test_with_your_paper_account() -> None:
    """One share, far below the market, and cancelled at once."""
    login = {"key": os.environ["ALPACA_PAPER_KEY"], "secret": os.environ["ALPACA_PAPER_SECRET"]}
    share = replace(ACME, symbol="F")

    class Ford(Names):
        async def get(self, instrument_id: UUID) -> Instrument:
            return share

        async def symbol(self, instrument_id: UUID) -> str:
            return "F"

        async def find(self, symbol: str) -> Instrument | None:
            return share if symbol == "F" else None

    broker = AlpacaBroker(ACCOUNT, login, SystemClock(), Ford())
    try:
        assert (await broker.account(ACCOUNT)).currency == "USD"
        assert await broker.find(f"qd-{uuid4().hex}") is None
        one = order((ACME, 1), limit="1.00")
        sent = await broker.submit(one, one.id)
        again = await broker.submit(one, one.id)
        assert again.broker_order_id == sent.broker_order_id
        await broker.cancel(one.id)
    finally:
        await broker.close()
