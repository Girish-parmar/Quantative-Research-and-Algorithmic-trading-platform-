"""Live prices of Alpaca in the documented format."""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID

import httpx
import pytest
from ledger_samples import FUTURE, option
from order_samples import ACME, OTHER, Names

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Quote
from quantdesk.core.errors import BrokerError
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Right
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.providers.alpaca import AlpacaPrices

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
CALL = option(Right.CALL, 110, ACME)
CONNECTED = [{"T": "success", "msg": "connected"}]
SIGNED_IN = [{"T": "success", "msg": "authenticated"}]
SUBSCRIBED = [{"T": "subscription", "trades": ["ACME"], "quotes": ["ACME"]}]
TRADE = {
    "T": "t", "i": 96921, "S": "ACME", "x": "D", "p": 126.55, "s": 7, "c": ["@", "I"],
    "t": "2026-03-02T14:59:59.123456789Z", "z": "C",
}  # fmt: skip
QUOTE = {
    "T": "q", "S": "ACME", "bx": "U", "bp": 87.66, "bs": 1, "ax": "X", "ap": 87.68, "as": 4, "c": ["R"],
    "t": "2026-03-02T14:59:58.5Z", "z": "C",
}  # fmt: skip


class Book(Names):
    other_is_unknown = False

    async def get(self, instrument_id: UUID) -> Instrument:
        return next(i for i in (ACME, OTHER, CALL, FUTURE) if i.id == instrument_id)

    async def symbol(self, instrument_id: UUID) -> str:
        item = await self.get(instrument_id)
        if item is OTHER and self.other_is_unknown:
            raise InstrumentNotFoundError("Alpaca has no name for it.")
        return item.symbol


class Socket:
    def __init__(self, messages: list[object], then: Callable[[], None]) -> None:
        self.messages, self.then = messages, then
        self.sent: list[Any] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        if not self.messages:
            self.then()
            raise TimeoutError  # nothing within a second
        found = self.messages.pop(0)
        if isinstance(found, Exception):
            raise found
        return json.dumps(found)


class Site:
    """Both addresses for prices."""

    def __init__(self, *messages: object) -> None:
        self.clock = SimulatedClock(NOW)
        self.socket = Socket(list(messages), lambda: self.clock.advance(self.step))
        self.step = timedelta(0)
        self.addresses: list[str] = []
        self.asked: list[httpx.Request] = []
        self.reply: Callable[[httpx.Request], httpx.Response] = lambda _: httpx.Response(500)
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._answer))
        self.source = AlpacaPrices(
            client, self.keys, Book(), self.clock,
            stock_feed="iex", option_feed="indicative", connect=self.connect, sleep=self.sleep,
        )  # fmt: skip

    async def keys(self) -> tuple[str, str]:
        return "key", "secret"

    async def sleep(self, seconds: float) -> None:
        self.clock.advance(self.step)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        return self.reply(request)

    @asynccontextmanager
    async def connect(self, address: str) -> AsyncIterator[Socket]:
        self.addresses.append(address)
        yield self.socket

    async def first(self, count: int, *items: Instrument) -> list[PriceEvent]:
        found: list[PriceEvent] = []
        async with aclosing(self.source.stream([item.id for item in items])) as events:
            async for event in events:
                found.append(event)
                if len(found) == count:
                    break
        return found


async def test_trades_and_quotes_of_shares() -> None:
    empty = QUOTE | {"bp": 0, "bs": 0}
    others = [QUOTE | {"S": "ELSE"}, {"T": "x", "S": "ACME"}]
    site = Site(CONNECTED, SIGNED_IN, SUBSCRIBED, [TRADE, QUOTE], [empty, *others])
    found = await site.first(7, ACME, OTHER, FUTURE)
    assert site.addresses == ["wss://stream.data.alpaca.markets/v2/iex"]
    assert site.socket.sent == [
        {"action": "auth", "key": "key", "secret": "secret"},
        {"action": "subscribe", "trades": ["ACME", "OTHR"], "quotes": ["ACME", "OTHR"]},
    ]
    at = datetime(2026, 3, 2, 14, 59, 59, 123456, tzinfo=UTC)
    quoted = datetime(2026, 3, 2, 14, 59, 58, 500000, tzinfo=UTC)
    assert found == [
        Beat(), Beat(), Trade(ACME.id, D("126.55"), D(7), at, NOW),
        Quote(ACME.id, D("87.66"), D("87.68"), D(1), D(4), quoted, NOW), Beat(),
        Quote(ACME.id, None, D("87.68"), None, D(4), quoted, NOW), Beat(),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("messages", "text"),
    [
        ([CONNECTED, [{"T": "error", "code": 402, "msg": "auth failed"}]], "does not know these keys"),
        ([CONNECTED, SIGNED_IN, [{"T": "error", "code": 405, "msg": "x"}]], "so many symbols"),
        ([CONNECTED, [{"T": "error", "code": 406, "msg": "x"}]], "Another program"),
        ([CONNECTED, SIGNED_IN, [{"T": "error", "code": 407, "msg": "x"}]], "error 407"),
        ([SIGNED_IN], "as expected"),
        ([CONNECTED, SIGNED_IN, [TRADE | {"p": "1"}]], "cannot be read"),
        ([CONNECTED, SIGNED_IN, [TRADE | {"t": "2026-03-02T14:59:59"}]], "cannot be read"),
        ([CONNECTED, SIGNED_IN, [{"T": "q", "S": "ACME"}]], "cannot be read"),
        ([CONNECTED, SIGNED_IN, ConnectionResetError()], "was lost"),
    ],
)
async def test_what_ends_the_connection(messages: list[object], text: str) -> None:
    with pytest.raises(BrokerError, match=text):
        await Site(*messages).first(9, ACME)


async def test_an_instrument_that_alpaca_does_not_know_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For example a made-up one that is still followed."""
    monkeypatch.setattr(Book, "other_is_unknown", True)
    site = Site(CONNECTED, SIGNED_IN, SUBSCRIBED, [TRADE])
    found = await site.first(3, OTHER, ACME)
    assert ACME.id in {event.instrument_id for event in found if isinstance(event, Trade)}
    assert OTHER.symbol not in json.dumps(site.socket.sent)


# ---- options ----


def option_quote(symbol: str, bid: float = 1.05) -> dict[str, Any]:
    quote = {"t": "2026-03-02T14:59:59Z", "bx": "A", "bp": bid, "bs": 12, "ax": "B", "ap": 1.15, "as": 3}
    return {symbol: quote | {"c": " "}}


async def test_options_are_asked_every_few_seconds() -> None:
    site = Site(CONNECTED, SIGNED_IN)
    site.step = timedelta(seconds=1)
    both = option_quote(CALL.symbol) | option_quote("OTHER")
    site.reply = lambda _: httpx.Response(200, json={"quotes": both})
    found = await site.first(12, ACME, CALL)
    quotes = [event for event in found if isinstance(event, Quote)]
    assert [(quote.available_at - NOW).seconds for quote in quotes] == [0, 3, 6]
    assert (quotes[0].instrument_id, quotes[0].bid, quotes[0].ask, quotes[0].bid_size) == (
        CALL.id, D("1.05"), D("1.15"), D(12),
    )  # fmt: skip
    asked = site.asked[0].url
    assert (asked.path, dict(asked.params)) == (
        "/v1beta1/options/quotes/latest", {"symbols": CALL.symbol, "feed": "indicative"},
    )  # fmt: skip


async def test_only_options_need_no_stream() -> None:
    site = Site()
    site.step = timedelta(seconds=1)
    site.reply = lambda _: httpx.Response(200, json={"quotes": option_quote(CALL.symbol)})
    found = await site.first(3, CALL)
    assert (type(found[0]), type(found[1]), site.addresses) == (Beat, Quote, [])


async def test_the_chain_is_read_to_the_end() -> None:
    site = Site()
    one = {"latestQuote": option_quote("A")["A"], "greeks": {"delta": 0.52, "gamma": 0.01, "vega": 1}}
    two = {"latestQuote": option_quote("B", 0)["B"]}
    pages = [
        {"snapshots": {"A": one, "C": {"latestTrade": {}}}, "next_page_token": "more"},
        {"snapshots": {"B": two}, "next_page_token": None},
    ]
    site.reply = lambda _: httpx.Response(200, json=pages[len(site.asked) - 1])
    a, b = await site.source.chain("ACME", date(2026, 3, 2), date(2026, 4, 1), D("70.123"), D(130))
    assert (a.symbol, a.bid, a.ask, a.delta, a.gamma) == ("A", D("1.05"), D("1.15"), D("0.52"), D("0.01"))
    assert (b.symbol, b.bid, b.delta) == ("B", None, None)
    assert dict(site.asked[1].url.params) == {
        "feed": "indicative", "limit": "1000", "expiration_date_gte": "2026-03-02",
        "expiration_date_lte": "2026-04-01", "strike_price_gte": "70.12", "strike_price_lte": "130.00",
        "page_token": "more",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("status", "content", "text"),
    [
        (403, b"{}", "data plan"),
        (500, b"", "status 500"),
        (200, b"<", "cannot be read"),
        (200, b"{}", "cannot be read"),
        (200, b'{"snapshots": {}, "next_page_token": "again"}', "too long"),
    ],
)
async def test_a_chain_without_a_good_answer(status: int, content: bytes, text: str) -> None:
    site = Site()
    site.reply = lambda _: httpx.Response(status, content=content)
    with pytest.raises(BrokerError, match=text):
        await site.source.chain("ACME", date(2026, 3, 2), date(2026, 4, 1), D(1), D(2))

    def lost(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("lost")

    site.reply = lost
    with pytest.raises(BrokerError, match="not answering"):
        await site.source.chain("ACME", date(2026, 3, 2), date(2026, 4, 1), D(1), D(2))
