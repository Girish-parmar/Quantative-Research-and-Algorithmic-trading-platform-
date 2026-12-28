"""Alpaca as its official pages describe it (2026-12-27), for tests. No real account was recorded.

Pages: reference/postorder, getallorders-1, getorderbyclientorderid, deleteorderbyorderid-1,
getaccountactivities-2, getaccount-1, getallopenpositions and docs/websocket-streaming.
The answers for an unknown order (404) and for an ID that is used twice (422) are not described there.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

import httpx

from quantdesk.core.clock import SimulatedClock

KEYS = {"key": "PKTESTTESTTEST", "secret": "very-secret-words"}
Row = dict[str, Any]


class Exchange:
    def __init__(self, clock: SimulatedClock, cash: int = 100_000) -> None:
        self.clock, self.cash = clock, D(cash)
        self.orders: list[Row] = []
        self.trades: list[Row] = []
        self.held: dict[str, D] = {}
        self.prices: dict[str, tuple[D, D, int]] = {}
        self.sent: list[Row] = []
        self.messages: list[Row] = []
        self.sockets: list[Socket] = []
        self.requests: list[httpx.Request] = []
        self.level, self.shorting, self.flags = 3, True, dict[str, object]()
        self.down = self.lose_reply = False
        self.refuse = ""
        self.late_trades = 0
        self.answer: Callable[[httpx.Request], httpx.Response | None] = lambda _: None
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def now(self) -> str:
        return f"{self.clock.now():%Y-%m-%dT%H:%M:%S.%f}789Z"

    # ---- web requests ----

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        special = self.answer(request)
        if special is not None:
            return special
        if self.down:
            raise httpx.ConnectError("down")
        if request.headers["APCA-API-KEY-ID"] != KEYS["key"]:
            return httpx.Response(401, json={"message": "unauthorized."})
        path, asked = request.url.path, dict(request.url.params)
        match request.method, path.removeprefix("/v2/").split("/"):
            case "GET", ["account"]:
                return httpx.Response(200, json=self._account())
            case "GET", ["positions"]:
                return httpx.Response(200, json=[self._position(s, q) for s, q in self.held.items() if q])
            case "GET", ["account", "activities"]:
                return httpx.Response(200, json=self._activities(asked))
            case "GET", ["orders:by_client_order_id"]:
                return self._one("client_order_id", asked["client_order_id"])
            case "GET", ["orders"]:
                return httpx.Response(200, json=self._list(asked))
            case "GET", ["orders", order_id]:
                return self._one("id", order_id)
            case "DELETE", ["orders", order_id]:
                return self._cancel(order_id)
            case "POST", ["orders"]:
                return self._new(json.loads(request.content))
        return httpx.Response(404, json={"message": "not a page"})

    def _account(self) -> Row:
        worth = sum((q * self.prices[s][0] * _times(s) for s, q in self.held.items()), D(0))
        return {
            "id": "a-1", "account_number": "PA1", "status": "ACTIVE", "currency": "USD",
            "cash": str(self.cash), "equity": str(self.cash + worth), "trading_blocked": False,
            "account_blocked": False, "trade_suspended_by_user": False, "shorting_enabled": self.shorting,
            "options_trading_level": self.level,
        } | self.flags  # fmt: skip

    def _position(self, symbol: str, quantity: D) -> Row:
        return {
            "symbol": symbol, "qty": str(quantity), "side": "long" if quantity > 0 else "short",
            "avg_entry_price": "100", "current_price": str(self.prices[symbol][0]),
            "asset_class": "us_option" if len(symbol) > 10 else "us_equity",
        }  # fmt: skip

    def _activities(self, asked: Row) -> list[Row]:
        assert asked["activity_types"] == "FILL"
        after = _time(asked.get("after", "2000-01-01T00:00:00Z"))
        if "order_id" in asked and self.late_trades:
            self.late_trades -= 1
            return []
        found = [
            t for t in self.trades
            if asked.get("order_id") in {None, t["order_id"]}
            and _time(t["transaction_time"]) > after
        ]  # fmt: skip
        if "page_token" in asked:
            ids = [t["id"] for t in found]
            found = found[ids.index(asked["page_token"]) + 1 :]
        return found[: int(asked["page_size"])]

    def _list(self, asked: Row) -> list[Row]:
        assert (asked["nested"], asked["direction"]) == ("true", "asc")
        found = [o for o in self.orders if asked["status"] == "all" or _open(o)]
        if "after_order_id" in asked:
            ids = [o["id"] for o in found]
            found = found[ids.index(asked["after_order_id"]) + 1 :]
        return found[: int(asked["limit"])]

    def _one(self, field: str, value: str) -> httpx.Response:
        for order in self.orders:
            if order[field] == value:
                return httpx.Response(200, json=order | ({} if field == "id" else {"legs": None}))
        return httpx.Response(404, json={"code": 40410000, "message": "order not found"})

    def _cancel(self, order_id: str) -> httpx.Response:
        (order,) = [o for o in self.orders if o["id"] == order_id]
        if not _open(order):
            return httpx.Response(422, json={"code": 42210000, "message": "order is not cancelable"})
        order["status"] = "canceled"
        self.tell("canceled", order)
        return httpx.Response(204)

    def _new(self, body: Row) -> httpx.Response:
        self.sent.append(body)
        if self.refuse:
            text, self.refuse = self.refuse, ""
            return httpx.Response(403, json={"code": 40310000, "message": text})
        if any(o["client_order_id"] == body["client_order_id"] for o in self.orders):
            return httpx.Response(422, json={"code": 40010001, "message": "client_order_id must be unique"})
        order = self.order(**body)
        if self.lose_reply:
            self.lose_reply = False
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, json=order)

    def order(self, **body: Any) -> Row:
        """It may also come from the person, in the app of the broker."""
        blank = {
            "client_order_id": str(uuid4()), "created_at": self.now(), "updated_at": self.now(),
            "filled_qty": "0", "filled_avg_price": None, "status": "new", "limit_price": None,
            "notional": None, "legs": None, "order_class": "", "asset_class": "us_equity",
            "position_intent": None, "qty": None,
        }  # fmt: skip
        order = blank | {"id": str(uuid4())} | body
        if order["order_class"] == "mleg":
            order |= {"symbol": "", "side": "", "asset_class": ""}
            order["legs"] = [
                blank | {"id": str(uuid4()), "client_order_id": str(uuid4()), "asset_class": "us_option"}
                | leg | {"qty": str(int(leg["ratio_qty"]) * int(body["qty"]))}
                for leg in body["legs"]
            ]  # fmt: skip
        self.orders.append(order)
        self.tell("new", order)
        return order

    # ---- the market ----

    def quote(self, symbol: str, bid: str, ask: str, size: int) -> None:
        self.prices[symbol] = D(bid), D(ask), size
        for order in [o for o in self.orders if _open(o)]:
            self._match(order)

    def _match(self, order: Row) -> None:
        parts = order["legs"] or [order]
        if any(part["symbol"] not in self.prices for part in parts):
            return
        price = sum((_sign(p) * self._price(p) * int(p.get("ratio_qty") or 1) for p in parts), D(0))
        limit = D(order["limit_price"]) * (1 if order["legs"] or order["side"] == "buy" else -1)
        left = D(order["qty"]) - D(order["filled_qty"])
        size = min(left, *(D(self.prices[p["symbol"]][2]) for p in parts))
        if price <= limit and size > 0:
            self.fill(order, size)

    def _price(self, part: Row) -> D:
        bid, ask, _ = self.prices[part["symbol"]]
        return ask if part["side"] == "buy" else bid

    def fill(self, order: Row, size: D) -> None:
        for part in order["legs"] or [order]:
            many, price = size * int(part.get("ratio_qty") or 1), self._price(part)
            symbol, change = part["symbol"], _sign(part) * many
            self.held[symbol] = self.held.get(symbol, D(0)) + change
            self.cash -= change * price * _times(symbol)
            if part is not order:
                part["filled_qty"] = str(D(part["filled_qty"]) + many)
            self.trades.append(
                {
                    "id": f"20260302{len(self.trades):09}::{uuid4()}", "activity_type": "FILL",
                    "transaction_time": self.now(), "order_id": part["id"], "symbol": symbol,
                    "side": part["side"], "qty": str(many), "price": str(price), "type": "fill",
                }
            )  # fmt: skip
        order["filled_qty"] = str(D(order["filled_qty"]) + size)
        whole = D(order["filled_qty"]) >= D(order["qty"])
        order["status"] = "filled" if whole else "partially_filled"
        self.tell("fill" if whole else "partial_fill", order)

    # ---- messages ----

    def tell(self, event: str, order: Row) -> None:
        order["updated_at"] = self.now()
        data = {"event": event, "timestamp": self.now(), "order": json.loads(json.dumps(order))}
        self.messages.append({"stream": "trade_updates", "data": data})
        for socket in self.sockets:
            socket.waiting.put_nowait(self.messages[-1])

    @asynccontextmanager
    async def connect(self, address: str) -> AsyncIterator["Socket"]:
        assert address == "wss://paper-api.alpaca.markets/stream"
        if self.down:
            raise ConnectionRefusedError
        socket = Socket(self)
        self.sockets.append(socket)
        try:
            yield socket
        finally:
            self.sockets.remove(socket)


class Socket:
    """The real one begins with now. This one also repeats what was before, for the contract tests."""

    def __init__(self, exchange: Exchange) -> None:
        self.exchange = exchange
        self.waiting: asyncio.Queue[Row | None] = asyncio.Queue()

    async def send(self, message: str) -> None:
        asked = json.loads(message)
        if asked["action"] == "auth":
            known = asked["key"] == KEYS["key"] and asked["secret"] == KEYS["secret"]
            status = "authorized" if known else "unauthorized"
            data: Row = {"status": status, "action": "authenticate"}
            self.waiting.put_nowait({"stream": "authorization", "data": data})
        else:
            self.waiting.put_nowait({"stream": "listening", "data": asked["data"]})
            for old in self.exchange.messages:
                self.waiting.put_nowait(old)

    async def recv(self) -> bytes:
        found = await self.waiting.get()
        if found is None:
            raise ConnectionResetError
        return json.dumps(found).encode()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            yield await self.recv()


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _open(order: Row) -> bool:
    return order["status"] not in {"filled", "canceled", "expired", "rejected", "replaced"}


def _sign(part: Row) -> int:
    return 1 if part["side"] == "buy" else -1


def _times(symbol: str) -> int:
    return 100 if len(symbol) > 10 else 1
