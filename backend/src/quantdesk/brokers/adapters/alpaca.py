"""Alpaca, paper account only, with plain web requests so that every number stays exact.

Checked on 2026-12-27:
- https://docs.alpaca.markets/us/reference/postorder.md (orders, 128 characters for our ID, refusals)
- https://docs.alpaca.markets/us/docs/options-level-3-trading.md (combined orders, signs, 4 legs)
- https://docs.alpaca.markets/us/docs/websocket-streaming.md (messages about orders)
- https://docs.alpaca.markets/us/reference/getaccountactivities-2.md (trades)
- https://docs.alpaca.markets/us/reference/getaccount-1.md and .../getallopenpositions.md
- https://docs.alpaca.markets/us/docs/paper-trading.md (paper accounts have no fees)
"""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from math import gcd
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
import websockets

from quantdesk.brokers.capabilities import Capabilities, reducing, refuse_impossible
from quantdesk.brokers.errors import (
    BrokerDownError,
    BrokerLoginError,
    BrokerRejectedError,
    ConnectionSettingsError,
)
from quantdesk.brokers.models import (
    BrokerAccount,
    BrokerOrder,
    BrokerPosition,
    BrokerUpdate,
    Submission,
)
from quantdesk.brokers.ports import Approved, InstrumentBook
from quantdesk.brokers.rate_limit import BrokerCalls, Need
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Fill, Leg, Mode, OrderState, Side
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.instruments.models import Instrument, Kind

PAPER = "https://paper-api.alpaca.markets"
_PAPER_HOST = "paper-api.alpaca.markets"
_CALLS_A_MINUTE = 90
"""Alpaca counts 200 a minute for the account. The trader and the watchdog share them (my choice)."""
_KEPT_FREE = 30
_SECONDS = 15
_LONGEST_ID = 128
_MOST_LEGS = 4
_SPREADS = 3
_BUY_OPTIONS = 2
"""The option levels of Alpaca: 2 may buy options, 3 may also trade spreads."""
_ORDERS_A_PAGE, _TRADES_A_PAGE, _MOST_PAGES = 500, 100, 200
_LOOK_BACK = timedelta(days=100)
"""An order works for 90 days at most, so an older one has no new trades."""
_WAITS = (0.0, 0.5, 1.0, 2.0)
_REMEMBER = timedelta(minutes=1)
_ZERO, _ONE = Decimal(0), Decimal(1)
_ENDED = {
    "filled": OrderState.FILLED,
    "canceled": OrderState.CANCELLED,
    "expired": OrderState.EXPIRED,
    "rejected": OrderState.REJECTED,
    "replaced": OrderState.CANCELLED,
}
_OPEN = {
    "new", "partially_filled", "done_for_day", "pending_cancel", "pending_replace", "accepted", "pending_new",
    "accepted_for_bidding", "pending_review", "stopped", "suspended", "calculated", "held",
}  # fmt: skip

type Row = Mapping[str, Any]


class Socket(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    def __aiter__(self) -> AsyncIterator[str | bytes]: ...


type Connect = Callable[[str], AbstractAsyncContextManager[Socket]]


class _RefusedError(BrokerRejectedError):
    """With the status, because "not found" can be good news."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def paper_only(address: str) -> str:
    """The live address is never used. Turning it on is the owner's decision in task T105."""
    parts = urlsplit(address)
    if (parts.scheme, parts.netloc) != ("https", _PAPER_HOST) or parts.path not in {"", "/"}:
        raise ConnectionSettingsError("Only the paper address of Alpaca can be used.")
    return PAPER


def read_keys(login: Mapping[str, str]) -> tuple[str, str]:
    key, secret = login.get("key", "").strip(), login.get("secret", "").strip()
    if set(login) != {"key", "secret"} or not key or not secret:
        raise ConnectionSettingsError("Alpaca needs a key and a secret, and nothing else.")
    return key, secret


class AlpacaBroker:
    def __init__(
        self,
        account_id: UUID,
        login: Mapping[str, str],
        clock: Clock,
        items: InstrumentBook,
        *,
        address: str = PAPER,
        client: httpx.AsyncClient | None = None,
        connect: Connect = websockets.connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._address = paper_only(address)
        self._keys = read_keys(login)
        self._account = account_id
        self._clock = clock
        self._items = items
        self._client = client or httpx.AsyncClient()
        self._connect = connect
        self._sleep = sleep
        self._calls = BrokerCalls(
            "Alpaca", clock, calls=_CALLS_A_MINUTE, period=timedelta(minutes=1), kept_free=_KEPT_FREE,
            sleep=sleep,
        )  # fmt: skip
        self._can: tuple[datetime, Capabilities] | None = None
        self._ours: dict[str, str] = {}
        """Our ID for each order and each leg of theirs, because trades only name theirs."""

    # ---- asking ----

    async def _ask(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, object] | None = None,
        need: Need = Need.NORMAL,
    ) -> Any:
        async def once() -> Any:
            key, secret = self._keys
            headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
            try:
                async with asyncio.timeout(_SECONDS):
                    reply = await self._client.request(
                        method, self._address + path, params=params, json=body, headers=headers
                    )
            except (httpx.TransportError, TimeoutError) as error:
                raise BrokerDownError("Alpaca is not answering.") from error
            return _read(reply)

        return await self._calls.run(once, need)

    def _check(self, account_id: UUID) -> None:
        if account_id != self._account:
            raise BrokerRejectedError("This connection belongs to another account.")

    # ---- the account ----

    async def capabilities(self, account_id: UUID) -> Capabilities:
        self._check(account_id)
        now = self._clock.now()
        if self._can is None or now - self._can[0] >= _REMEMBER:
            self._can = now, _capabilities(await self._ask("GET", "/v2/account"))
        return self._can[1]

    async def account(self, account_id: UUID) -> BrokerAccount:
        self._check(account_id)
        row = await self._ask("GET", "/v2/account")
        with _Readable():
            reasons = [n for n in ("trading_blocked", "account_blocked", "trade_suspended_by_user") if row[n]]
            if row["status"] != "ACTIVE":
                reasons.append(f"status {row['status']}")
            return BrokerAccount(
                account_id, _number(row["equity"]), _number(row["cash"]), str(row["currency"]),
                trading_blocked=bool(reasons), as_of=self._clock.now(), reason=", ".join(reasons),
            )  # fmt: skip

    async def positions(self, account_id: UUID) -> Sequence[BrokerPosition]:
        self._check(account_id)
        rows = await self._ask("GET", "/v2/positions", need=Need.URGENT)
        found = []
        with _Readable():
            for row in rows:
                item = await self._items.find(row["symbol"])
                size = abs(_number(row["qty"]))
                found.append(
                    BrokerPosition(
                        item.id if item else None,
                        row["symbol"],
                        -size if row["side"] == "short" else size,
                        _maybe(row.get("avg_entry_price")),
                        _maybe(row.get("current_price")),
                    )
                )
        return found

    # ---- sending ----

    async def submit(self, order: Approved, client_order_id: str) -> Submission:
        intent = order.intent
        self._check(intent.account_id)
        if intent.mode is not Mode.PAPER:
            raise BrokerRejectedError("Only paper orders are sent to Alpaca.")
        return await self._send(intent.legs, intent.limit_price, client_order_id, Need.NORMAL)

    async def _send(
        self, legs: tuple[Leg, ...], limit: Decimal | None, client_order_id: str, need: Need
    ) -> Submission:
        items = {leg.instrument_id: await self._items.get(leg.instrument_id) for leg in legs}
        refuse_impossible(await self.capabilities(self._account), legs, limit, items, client_order_id)
        if len(legs) > 1 and any(item.kind is not Kind.OPTION for item in items.values()):
            raise BrokerRejectedError("Alpaca combines only options with each other, not with shares.")
        body = await self._body(legs, items, limit or _ZERO, client_order_id)
        try:
            row = await self._ask("POST", "/v2/orders", body=body, need=need)
        except BrokerRejectedError:
            known = await self.find(client_order_id)  # a second order with the same ID is refused too
            if known is None:
                raise
            return Submission(client_order_id, known.broker_order_id, known.state)
        found = await self._order(row)
        return Submission(client_order_id, found.broker_order_id, found.state)

    async def _body(
        self, legs: tuple[Leg, ...], items: Mapping[UUID, Instrument], limit: Decimal, client_order_id: str
    ) -> dict[str, object]:
        body: dict[str, object] = {
            "client_order_id": client_order_id,
            "type": "limit",
            "time_in_force": "day",
            "limit_price": f"{limit:f}",
        }
        parts = []
        for leg in legs:
            part: dict[str, object] = {
                "symbol": await self._items.symbol(leg.instrument_id),
                "side": leg.side.value,
            }
            if items[leg.instrument_id].kind is Kind.OPTION:
                part["position_intent"] = f"{leg.side.value}_to_{'open' if leg.opens_position else 'close'}"
            parts.append(part)
        if len(legs) == 1:
            return body | parts[0] | {"qty": f"{int(legs[0].quantity)}"}
        units = gcd(*(int(leg.quantity) for leg in legs))
        for part, leg in zip(parts, legs, strict=True):
            part["ratio_qty"] = f"{int(leg.quantity) // units}"
        # Like ours, their price is for one unit: above zero we pay, below zero we receive.
        return body | {"order_class": "mleg", "qty": f"{units}", "legs": parts}

    async def reduce_position(
        self, account_id: UUID, instrument_id: UUID, quantity: Decimal, limit: Decimal, client_order_id: str
    ) -> Submission:
        self._check(account_id)
        known = await self.find(client_order_id)
        if known is not None:
            return Submission(client_order_id, known.broker_order_id, known.state)
        held = {item.instrument_id: item.quantity for item in await self.positions(account_id)}
        working = await self.open_orders(account_id)
        side, size = reducing(held.get(instrument_id, _ZERO), working, instrument_id, quantity)
        leg = Leg(instrument_id, side, size, opens_position=False)
        return await self._send((leg,), limit, client_order_id, Need.URGENT)

    async def cancel(self, client_order_id: str) -> None:
        found = await self.find(client_order_id)
        if found is not None and found.is_open:
            await self._cancel(found)

    async def _cancel(self, order: BrokerOrder) -> None:
        try:
            await self._ask("DELETE", f"/v2/orders/{order.broker_order_id}", need=Need.URGENT)
        except _RefusedError:
            now = await self.find(order.client_order_id)
            if now is not None and now.is_open:
                raise

    async def cancel_all(self, account_id: UUID) -> None:
        """One by one, so that one order that cannot be cancelled does not save the others."""
        problem: BrokerRejectedError | None = None
        for order in await self.open_orders(account_id):
            try:
                await self._cancel(order)
            except BrokerRejectedError as error:
                problem = error
        if problem is not None:
            raise problem

    async def replace(self, client_order_id: str, new_limit: Decimal) -> Submission:
        raise BrokerRejectedError("Alpaca makes a new order with a new ID. Cancel this one instead.")

    # ---- orders and trades ----

    async def find(self, client_order_id: str) -> BrokerOrder | None:
        try:
            row = await self._ask(
                "GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_order_id},
                need=Need.URGENT,
            )  # fmt: skip
        except _RefusedError as error:
            if error.status == httpx.codes.NOT_FOUND:
                return None
            raise BrokerDownError("Alpaca did not say whether it has this order.") from error
        with _Readable():
            if row.get("order_class") == "mleg" and not row.get("legs"):
                row = await self._ask("GET", f"/v2/orders/{row['id']}", params={"nested": "true"})
        return await self._order(row)

    async def open_orders(self, account_id: UUID) -> Sequence[BrokerOrder]:
        self._check(account_id)
        rows = await self._list({"status": "open"}, Need.URGENT)
        found = [await self._order(row) for row in rows]
        return [order for order in found if order.is_open]

    async def _list(self, asked: Mapping[str, str], need: Need = Need.NORMAL) -> list[Row]:
        found: list[Row] = []
        asked = {**asked, "limit": str(_ORDERS_A_PAGE), "nested": "true", "direction": "asc"}
        for _ in range(_MOST_PAGES):
            rows = await self._ask("GET", "/v2/orders", params=asked, need=need)
            with _Readable():
                found.extend(rows)
                if len(rows) < _ORDERS_A_PAGE:
                    return found
                asked = asked | {"after_order_id": rows[-1]["id"]}
        raise BrokerDownError("Alpaca keeps sending orders.")

    async def _order(self, row: Row) -> BrokerOrder:
        with _Readable():
            parts = row["legs"] if row.get("order_class") == "mleg" else [row]
            legs, filled = [], []
            for part in parts:
                done = _number(part.get("filled_qty") or "0")
                size = _maybe(part.get("qty"))
                if size is None:  # an order for an amount of money, made by hand
                    size = done or _ONE
                opens = not str(part.get("position_intent") or "").endswith("_to_close")
                legs.append(Leg(await self._id_of(part["symbol"]), _side(part["side"]), size, opens))
                filled.append(done)
                self._ours[part["id"]] = row["client_order_id"]
            self._ours[row["id"]] = row["client_order_id"]
            return BrokerOrder(
                row["client_order_id"], row["id"], tuple(legs), _maybe(row.get("limit_price")),
                _state(row["status"], any(filled)), tuple(filled),
                _time(row.get("updated_at") or row["created_at"]),
                str(row.get("broker_reason") or ("replaced" if row["status"] == "replaced" else "")),
            )  # fmt: skip

    async def _id_of(self, symbol: str) -> UUID:
        """What we do not know gets an ID that no instrument of ours has."""
        item = await self._items.find(symbol)
        return item.id if item else uuid5(NAMESPACE_URL, f"alpaca:{symbol}")

    async def fills(self, account_id: UUID, since: datetime) -> Sequence[Fill]:
        self._check(account_id)
        before = (since - timedelta(seconds=1)).astimezone(UTC)  # they leave out the moment itself
        rows = await self._trades({"after": f"{before:%Y-%m-%dT%H:%M:%SZ}"})
        with _Readable():
            if any(row["order_id"] not in self._ours for row in rows):
                first = (since - _LOOK_BACK).astimezone(UTC).isoformat()
                for order in await self._list({"status": "all", "after": first}):
                    await self._order(order)
            found = [await self._fill(row) for row in rows]
        return [fill for fill in found if fill.filled_at >= since]

    async def _trades(self, asked: Mapping[str, str]) -> list[Row]:
        found: list[Row] = []
        asked = {**asked, "activity_types": "FILL", "direction": "asc", "page_size": str(_TRADES_A_PAGE)}
        for _ in range(_MOST_PAGES):
            rows = await self._ask("GET", "/v2/account/activities", params=asked)
            with _Readable():
                found.extend(rows)
                if len(rows) < _TRADES_A_PAGE:
                    return found
                asked = asked | {"page_token": rows[-1]["id"]}
        raise BrokerDownError("Alpaca keeps sending trades.")

    async def _fill(self, row: Row) -> Fill:
        return Fill(
            row["id"],
            self._ours.get(row["order_id"], f"unknown-{row['order_id']}"),
            await self._id_of(row["symbol"]),
            _side(row["side"]),
            _number(row["qty"]),
            _number(row["price"]),
            _ZERO,  # a paper account has none
            _time(row["transaction_time"]),
        )

    # ---- messages ----

    async def updates(self, account_id: UUID) -> AsyncGenerator[BrokerUpdate | None]:
        self._check(account_id)
        told: set[str] = set()
        try:
            async with self._connect(self._address.replace("https", "wss") + "/stream") as socket:
                await self._sign_in(socket)
                yield None
                async for message in socket:
                    data = _event(message)
                    if data is not None:
                        async for update in self._tell(data, told):
                            yield update
        except (websockets.WebSocketException, OSError) as error:
            raise BrokerDownError("The connection to Alpaca was lost.") from error

    async def _sign_in(self, socket: Socket) -> None:
        key, secret = self._keys
        async with asyncio.timeout(_SECONDS):
            await socket.send(json.dumps({"action": "auth", "key": key, "secret": secret}))
            with _Readable():
                if _parse(await socket.recv())["data"]["status"] != "authorized":
                    raise BrokerLoginError("Alpaca does not know these keys.")
            await socket.send(json.dumps({"action": "listen", "data": {"streams": ["trade_updates"]}}))
            with _Readable():
                if "trade_updates" not in _parse(await socket.recv())["data"]["streams"]:
                    raise BrokerDownError("Alpaca does not send messages about orders.")

    async def _tell(self, data: Row, told: set[str]) -> AsyncIterator[BrokerUpdate]:
        """Trades are always read from the list of activities. So the same trade always has the same ID."""
        with _Readable():
            order = await self._order(data["order"])
            stamp = data.get("timestamp") or data.get("at") or data["order"].get("updated_at")
            event_id = f"{data['event']}/{order.broker_order_id}/{stamp}"
            is_trade = data["event"] in {"fill", "partial_fill"}
        new = await self._new_trades(order, data["order"], told) if is_trade else []
        for fill in new:
            told.add(fill.broker_fill_id)
            yield BrokerUpdate(f"fill/{fill.broker_fill_id}", order, fill)
        if not new:
            yield BrokerUpdate(event_id, order)

    async def _new_trades(self, order: BrokerOrder, row: Row, told: set[str]) -> list[Fill]:
        """The list can be a moment behind the message. If it stays behind, the next comparison finds it."""
        with _Readable():
            ids = [part["id"] for part in row.get("legs") or ()] or [row["id"]]
        found: list[Fill] = []
        for wait in _WAITS:
            await self._sleep(wait)
            rows = [item for one in ids for item in await self._trades({"order_id": one})]
            with _Readable():
                found = [await self._fill(item) for item in rows]
            if sum((fill.quantity for fill in found), _ZERO) >= sum(order.filled, _ZERO):
                break
        return [fill for fill in found if fill.broker_fill_id not in told]

    async def close(self) -> None:
        await self._client.aclose()


# ---- reading what they send ----


class _Readable:
    """An answer in another form is no answer. Nothing is guessed."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        if isinstance(error, KeyError | ValueError | TypeError | AttributeError | InvalidOperation):
            raise BrokerDownError("Alpaca sent an answer that cannot be read.") from error


def _parse(data: str | bytes) -> Any:
    return json.loads(data, parse_float=Decimal)


def _read(reply: httpx.Response) -> Any:
    status = reply.status_code
    if status == httpx.codes.NO_CONTENT:
        return None
    if status == httpx.codes.TOO_MANY_REQUESTS:
        raise BrokerError(
            "Alpaca received too many requests.",
            action="It is tried again automatically.",
            code=ErrorCode.BROKER_RATE_LIMIT,
        )
    if status == httpx.codes.UNAUTHORIZED:
        raise BrokerLoginError("Alpaca does not know these keys.", action="Connect it again with new keys.")
    if status >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise BrokerDownError(f"Alpaca has a problem (status {status}).")
    with _Readable():
        answer = _parse(reply.content)
        if status < httpx.codes.MULTIPLE_CHOICES:
            return answer
        text = str(answer["message"])[:200]
        if status == httpx.codes.FORBIDDEN and "code" not in answer:
            raise BrokerLoginError("Alpaca refused these keys.", action="Connect it again with new keys.")
    raise _RefusedError(f"Alpaca refused: {text}.", status)


def _event(message: str | bytes) -> Row | None:
    with _Readable():
        found = _parse(message)
        if found.get("stream") != "trade_updates":
            if (found.get("data") or {}).get("error_message") or found.get("action") == "error":
                raise BrokerDownError("Alpaca ended the connection with an error.")
            return None
        data: Row = found["data"]
        return data


def _capabilities(row: Row) -> Capabilities:
    with _Readable():
        level, short = int(row.get("options_trading_level") or 0), bool(row["shorting_enabled"])
    kinds = {Kind.SHARE, Kind.ETF} | ({Kind.OPTION} if level >= _BUY_OPTIONS else set())
    return Capabilities(
        frozenset(kinds),
        most_legs=_MOST_LEGS if level >= _SPREADS else 1,
        can_replace=False,
        can_short=short,
        longest_client_id=_LONGEST_ID,
        notes=(
            "Paper account: no fees, no dividends, and sizes are not compared with the market.",
            f"Option level {level}.",
        ),
    )


def _number(value: object) -> Decimal:
    if not isinstance(value, str | int | Decimal) or isinstance(value, bool):
        raise ValueError("not a number")  # noqa: TRY004 - one kind of error for everything unreadable
    found = Decimal(value)
    if not found.is_finite():
        raise ValueError("not a finite number")
    return found


def _maybe(value: object) -> Decimal | None:
    return None if value is None else _number(value)


def _side(value: str) -> Side:
    return {"buy": Side.BUY, "sell": Side.SELL, "sell_short": Side.SELL}[value]


def _time(value: str) -> datetime:
    found = datetime.fromisoformat(value)
    if found.tzinfo is None:
        raise ValueError("a time without a zone")
    return found.astimezone(UTC)


def _state(status: str, has_trades: bool) -> OrderState:
    if status in _ENDED:
        return _ENDED[status]
    if status not in _OPEN:
        raise ValueError(f"unknown status {status}")
    return OrderState.PARTLY_FILLED if has_trades else OrderState.ACCEPTED
