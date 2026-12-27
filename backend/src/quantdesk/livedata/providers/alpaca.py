"""Live prices from Alpaca: a stream for shares, and a question every few seconds for options.

Checked on 2026-12-27:
- https://docs.alpaca.markets/us/docs/streaming-market-data.md and .../real-time-stock-pricing-data.md
- https://docs.alpaca.markets/us/reference/optionlatestquotes.md and .../optionchain.md
- https://docs.alpaca.markets/us/docs/about-market-data-api.md (30 symbols and one connection when free)

The free plan has trades of one exchange only (IEX), and option prices that Alpaca changed ("indicative").
"""

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import batched
from typing import Any, Protocol
from uuid import UUID

import httpx
import websockets

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Quote
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.retry import RateLimit
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.livedata.models import Beat, PriceEvent, Trade

_STREAM = "wss://stream.data.alpaca.markets/v2/"
_ADDRESS = "https://data.alpaca.markets"
_CALLS_A_MINUTE = 100
"""They allow 200. The other half is for past prices (my choice)."""
_ASK_OPTIONS_EVERY = timedelta(seconds=3)
"""My choice."""
_OPTIONS_A_CALL, _CHAIN_PAGE, _MOST_PAGES = 100, 1000, 20
_SECONDS = 10
_LIMIT_ERRORS = {
    402: "Alpaca does not know these keys.",
    405: "Your Alpaca plan does not allow so many symbols at once.",
    406: "Another program already uses the only price connection of your Alpaca account.",
    409: "Your Alpaca plan does not include this price source.",
}

type Row = Mapping[str, Any]
type Keys = Callable[[], Awaitable[tuple[str, str]]]


class SymbolBook(Protocol):
    async def get(self, instrument_id: UUID) -> Instrument: ...
    async def symbol(self, instrument_id: UUID) -> str: ...


class Socket(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...


type Connect = Callable[[str], AbstractAsyncContextManager[Socket]]


@dataclass(frozen=True, slots=True)
class OptionPrice:
    symbol: str
    bid: Decimal | None
    ask: Decimal | None
    quoted_at: datetime
    delta: Decimal | None
    gamma: Decimal | None


def _down(text: str, code: ErrorCode = ErrorCode.BROKER_DOWN) -> BrokerError:
    return BrokerError(text, action="It is tried again automatically.", code=code)


class AlpacaPrices:
    name = "alpaca"

    def __init__(
        self,
        client: httpx.AsyncClient,
        keys: Keys,
        items: SymbolBook,
        clock: Clock,
        *,
        stock_feed: str,
        option_feed: str,
        connect: Connect = websockets.connect,
        silence: float = 1,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._keys = keys
        self._items = items
        self._clock = clock
        self._stock_feed = stock_feed
        self._option_feed = option_feed
        self._connect = connect
        self._silence = silence
        self._sleep = sleep
        self._limit = RateLimit(_CALLS_A_MINUTE, timedelta(minutes=1), clock, sleep)

    async def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        shares: dict[str, UUID] = {}
        options: dict[str, UUID] = {}
        for instrument_id in instrument_ids:
            kind = (await self._items.get(instrument_id)).kind
            if kind is Kind.FUTURE:  # Alpaca has none
                continue
            chosen = options if kind is Kind.OPTION else shares
            try:
                chosen[await self._items.symbol(instrument_id)] = instrument_id
            except InstrumentNotFoundError:
                continue  # Alpaca does not know it, for example a made-up one. The others still get prices.
        source = self._shares(shares) if shares else self._nothing()
        ask_at = self._clock.now()
        try:
            async for event in source:
                yield event
                if options and self._clock.now() >= ask_at:
                    for quote in await self._option_quotes(options):
                        yield quote
                    ask_at = self._clock.now() + _ASK_OPTIONS_EVERY
        finally:
            await source.aclose()

    async def _nothing(self) -> AsyncGenerator[PriceEvent]:
        while True:
            yield Beat()
            await self._sleep(self._silence)

    # ---- shares ----

    async def _shares(self, ids: Mapping[str, UUID]) -> AsyncGenerator[PriceEvent]:
        key, secret = await self._keys()
        try:
            async with self._connect(_STREAM + self._stock_feed) as socket:
                await _expect(socket, "connected")
                await socket.send(json.dumps({"action": "auth", "key": key, "secret": secret}))
                await _expect(socket, "authenticated")
                symbols = sorted(ids)
                await socket.send(json.dumps({"action": "subscribe", "trades": symbols, "quotes": symbols}))
                while True:
                    yield Beat()
                    try:
                        async with asyncio.timeout(self._silence):
                            message = await socket.recv()
                    except TimeoutError:
                        continue  # nobody trades, but the connection is there
                    for event in self._read(message, ids):
                        yield event
        except (websockets.WebSocketException, OSError) as error:
            raise _down("The connection to Alpaca's prices was lost.") from error

    def _read(self, message: str | bytes, ids: Mapping[str, UUID]) -> list[PriceEvent]:
        found: list[PriceEvent] = []
        now = self._clock.now()
        try:
            for row in _rows(message):
                instrument_id = ids.get(row.get("S", ""))
                if instrument_id is None:
                    continue
                if row["T"] == "t":
                    price, size = _number(row["p"]), _number(row["s"])
                    found.append(Trade(instrument_id, price, size, _time(row["t"]), now))
                elif row["T"] == "q":
                    found.append(_quote(row, instrument_id, now))
        except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation) as error:
            raise _down("Alpaca sent a price that cannot be read.") from error
        return found

    # ---- options ----

    async def _option_quotes(self, ids: Mapping[str, UUID]) -> list[Quote]:
        found = []
        for symbols in batched(sorted(ids), _OPTIONS_A_CALL, strict=False):
            asked = {"symbols": ",".join(symbols), "feed": self._option_feed}
            answer = await self._ask("/v1beta1/options/quotes/latest", asked)
            with_ids = [(ids[symbol], row) for symbol, row in answer["quotes"].items() if symbol in ids]
            now = self._clock.now()
            try:
                found += [_quote(row, instrument_id, now) for instrument_id, row in with_ids]
            except (KeyError, ValueError, TypeError, InvalidOperation) as error:
                raise _down("Alpaca sent a price that cannot be read.") from error
        return found

    async def chain(
        self, underlying: str, first: date, last: date, lowest: Decimal, highest: Decimal
    ) -> list[OptionPrice]:
        """Every option between these days and strikes, with its Greeks."""
        asked = {
            "feed": self._option_feed, "limit": str(_CHAIN_PAGE),
            "expiration_date_gte": first.isoformat(), "expiration_date_lte": last.isoformat(),
            "strike_price_gte": f"{lowest:.2f}", "strike_price_lte": f"{highest:.2f}",
        }  # fmt: skip
        found: list[OptionPrice] = []
        for _ in range(_MOST_PAGES):
            answer = await self._ask(f"/v1beta1/options/snapshots/{underlying}", asked)
            try:
                found += [_option(s, row) for s, row in answer["snapshots"].items() if row.get("latestQuote")]
                token = answer["next_page_token"]
            except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation) as error:
                raise _down("Alpaca sent a price that cannot be read.") from error
            if token is None:
                return found
            asked["page_token"] = token
        raise _down("This option chain is too long.")

    async def _ask(self, path: str, asked: Mapping[str, str]) -> Any:
        key, secret = await self._keys()
        headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        await self._limit.wait()
        try:
            async with asyncio.timeout(_SECONDS):
                reply = await self._client.get(_ADDRESS + path, params=dict(asked), headers=headers)
        except (httpx.TransportError, TimeoutError) as error:
            raise _down("Alpaca is not answering.") from error
        if reply.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            text = "Alpaca refused the keys, or your data plan does not include this."
            raise _down(text, ErrorCode.BROKER_LOGIN_NEEDED)
        if reply.status_code != httpx.codes.OK:
            raise _down(f"Alpaca gave no prices (status {reply.status_code}).")
        try:
            return json.loads(reply.content, parse_float=Decimal)
        except ValueError as error:
            raise _down("Alpaca sent an answer that cannot be read.") from error


async def _expect(socket: Socket, wanted: str) -> None:
    async with asyncio.timeout(_SECONDS):
        rows = _rows(await socket.recv())
    if not any(row.get("T") == "success" and row.get("msg") == wanted for row in rows):
        raise _down("Alpaca's prices do not answer as expected.")


def _rows(message: str | bytes) -> list[Row]:
    rows: list[Row] = json.loads(message, parse_float=Decimal)
    for row in rows:
        if row.get("T") == "error":
            code = int(row.get("code") or 0)
            login = ErrorCode.BROKER_LOGIN_NEEDED if code in _LIMIT_ERRORS else ErrorCode.BROKER_DOWN
            raise _down(_LIMIT_ERRORS.get(code, f"Alpaca's prices ended with error {code}."), login)
    return rows


def _quote(row: Row, instrument_id: UUID, now: datetime) -> Quote:
    """Sizes are read as shares. If they are lots, there is more to trade than we think, never less."""
    bid, ask = _side(row["bp"]), _side(row["ap"])
    sizes = _number(row["bs"]) if bid else None, _number(row["as"]) if ask else None
    return Quote(instrument_id, bid, ask, *sizes, _time(row["t"]), now)


def _option(symbol: str, row: Row) -> OptionPrice:
    quote, greeks = row["latestQuote"], row.get("greeks") or {}
    delta, gamma = (None if greeks.get(n) is None else _number(greeks[n]) for n in ("delta", "gamma"))
    return OptionPrice(symbol, _side(quote["bp"]), _side(quote["ap"]), _time(quote["t"]), delta, gamma)


def _side(value: object) -> Decimal | None:
    """Zero means that nobody offers."""
    return _number(value) or None


def _number(value: object) -> Decimal:
    if not isinstance(value, int | Decimal) or isinstance(value, bool):
        raise ValueError("not a number")  # noqa: TRY004 - one kind of error for everything unreadable
    found = Decimal(value)
    if not found.is_finite():
        raise ValueError("not a finite number")
    return found


def _time(value: str) -> datetime:
    found = datetime.fromisoformat(value)
    if found.tzinfo is None:
        raise ValueError("a time without a zone")
    return found.astimezone(UTC)
