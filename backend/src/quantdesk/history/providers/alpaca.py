"""Past prices from Alpaca, read with plain web requests so that every number stays exact.

Checked on 2026-12-26:
- https://docs.alpaca.markets/us/docs/about-market-data-api.md (limits, first day, 15 minutes)
- https://docs.alpaca.markets/us/reference/stockbars and .../optionbars (format)
- https://docs.alpaca.markets/us/docs/historical-option-data (first day of options)
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Timeframe, TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.retry import RateLimit, retry_read
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment, Fetched, RawBar
from quantdesk.instruments.models import Kind, Source

_ADDRESS = "https://data.alpaca.markets"
_NEW_YORK = ZoneInfo("America/New_York")
_NAMES = {
    Timeframe.M1: "1Min",
    Timeframe.M5: "5Min",
    Timeframe.M15: "15Min",
    Timeframe.M30: "30Min",
    Timeframe.D1: "1Day",
}
_CALLS_A_MINUTE = 200
_PAGE = 10_000
_MOST_PAGES = 1000
_DELAY = timedelta(minutes=16)
"""The free plan does not give the latest 15 minutes."""
_SECONDS = 30
_WITH_WAITING = 600

type _Values = tuple[Decimal, Decimal, Decimal, Decimal, Decimal]
type _Item = tuple[datetime, _Values]
type Keys = Callable[[], Awaitable[tuple[str, str]]]


def _down(text: str) -> BrokerError:
    return BrokerError(text, action="It is tried again automatically.", code=ErrorCode.BROKER_DOWN)


class AlpacaHistory:
    adjustment = Adjustment.RAW
    symbols = Source.ALPACA

    def __init__(
        self,
        client: httpx.AsyncClient,
        keys: Keys,
        calendar: TradingCalendar,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._keys = keys
        self._calendar = calendar
        self._clock = clock
        self._sleep = sleep
        self._limit = RateLimit(_CALLS_A_MINUTE, timedelta(seconds=60), clock, sleep)

    def first_day(self, kind: Kind) -> date | None:
        return date(2024, 2, 1) if kind is Kind.OPTION else date(2016, 1, 1)

    def newest(self, now: datetime) -> datetime:
        return now - _DELAY

    async def fetch(
        self, symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched:
        if timeframe not in _NAMES:
            raise HistoryError("Alpaca's hours do not start at the opening time. Use 30 minutes instead.")
        # A day bar is stamped with midnight, which can lie before the asked start.
        first = start - timedelta(days=1) if timeframe is Timeframe.D1 else start
        asked = {
            "symbols": symbol,
            "timeframe": _NAMES[timeframe],
            "start": first.astimezone(UTC).isoformat(),
            "end": (end - timedelta(seconds=1)).astimezone(UTC).isoformat(),  # they include the end
            "limit": str(_PAGE),
            "sort": "asc",
        }
        path = "/v1beta1/options/bars"
        if kind is not Kind.OPTION:
            path = "/v2/stocks/bars"
            asked |= {"adjustment": "raw", "feed": "sip", "asof": f"{end:%Y-%m-%d}"}
        bars, originals = await self._pages(path, asked, symbol)
        found = [bar for item in bars if (bar := self._bar(item, timeframe)) and start <= bar.start < end]
        return Fetched(tuple(found), tuple((data, "json") for data in originals))

    async def _pages(self, path: str, asked: dict[str, str], symbol: str) -> tuple[list[_Item], list[bytes]]:
        bars: list[_Item] = []
        originals: list[bytes] = []
        seen: set[str] = set()
        while len(originals) < _MOST_PAGES:
            ask = partial(self._page, path, asked, symbol)
            data, page, token = await retry_read(ask, timeout=_WITH_WAITING, sleep=self._sleep)
            bars.extend(page)
            originals.append(data)
            if token is None:
                return bars, originals
            if token in seen:
                break
            seen.add(token)
            asked = asked | {"page_token": token}
        raise _down("Alpaca keeps sending the same page.")

    async def _page(
        self, path: str, asked: dict[str, str], symbol: str
    ) -> tuple[bytes, list[_Item], str | None]:
        key, secret = await self._keys()
        headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        await self._limit.wait()
        try:
            async with asyncio.timeout(_SECONDS):
                reply = await self._client.get(_ADDRESS + path, params=asked, headers=headers)
        except (httpx.TransportError, TimeoutError) as error:
            raise _down("Alpaca is not answering.") from error
        self._check_status(reply)
        try:
            page, token = _parse(reply.content, symbol)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise _down("Alpaca sent an answer that cannot be read.") from error
        return reply.content, page, token

    def _check_status(self, reply: httpx.Response) -> None:
        status = reply.status_code
        if status == httpx.codes.OK:
            return
        if status == httpx.codes.TOO_MANY_REQUESTS:
            raise BrokerError(
                "Alpaca received too many requests.",
                action="It is tried again automatically.",
                code=ErrorCode.BROKER_RATE_LIMIT,
                retry_after=self._seconds_until(reply.headers.get("X-RateLimit-Reset", "")),
            )
        if status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise BrokerError(
                "Alpaca refused the keys, or your data plan does not include this.",
                action="Check your Alpaca keys and data plan.",
                code=ErrorCode.BROKER_LOGIN_NEEDED,
            )
        if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise _down(f"Alpaca has a problem (status {status}).")
        raise BrokerError(
            f"Alpaca refused this question (status {status}).",
            action="Check the symbol and the period.",
            code=ErrorCode.BROKER_REJECTED,
        )

    def _seconds_until(self, epoch: str) -> float | None:
        if not epoch.isdigit():
            return None
        return min(max(int(epoch) - self._clock.now().timestamp(), 1), 60)

    def _bar(self, item: _Item, timeframe: Timeframe) -> RawBar | None:
        """None for the hours before the open and after the close. They stay in the saved original."""
        start, values = item
        session = self._calendar.session(start.astimezone(_NEW_YORK).date())
        if session is None:
            return None
        if timeframe is Timeframe.D1:
            return RawBar(session.opens, session.closes, *values)
        times = session.bar_at(start, timeframe)
        return RawBar(start, times[1], *values) if times else None


def _refuse(text: str) -> None:
    raise ValueError(f"{text} is not a number")


def _parse(data: bytes, symbol: str) -> tuple[list[_Item], str | None]:
    answer = json.loads(data, parse_float=Decimal, parse_int=Decimal, parse_constant=_refuse)
    token, by_symbol = answer["next_page_token"], answer["bars"]
    if not set(by_symbol) <= {symbol} or not isinstance(token, str | None):
        raise ValueError("another symbol or token")
    return [_read(item) for item in by_symbol.get(symbol, [])], token


def _read(item: dict[str, Any]) -> _Item:
    o, h, low, c, v = (item[name] for name in "ohlcv")
    if not all(isinstance(value, Decimal) for value in (o, h, low, c, v)):
        raise ValueError("a price is not a number")
    moment = datetime.fromisoformat(item["t"])
    if moment.tzinfo is None:
        raise ValueError("a time without a zone")
    return moment.astimezone(UTC), (o, h, low, c, v)
