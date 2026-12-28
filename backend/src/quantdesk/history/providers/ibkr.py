"""Past prices from Interactive Brokers, through a connection that is already open (see T065).

Checked on 2026-12-26:
- https://interactivebrokers.github.io/tws-api/historical_limitations.html (limits and lengths)
- https://interactivebrokers.github.io/tws-api/historical_bars.html (TRADES is adjusted for splits)

The 10-minute limit is written for bars below one minute. We keep it for all bars, to be safe.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import batched
from typing import Any, Protocol

from ib_async import BarData, Contract
from ib_async.wrapper import RequestError

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Session, Timeframe, TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.retry import RateLimit, retry_read
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment, Fetched, RawBar
from quantdesk.instruments.models import Kind, Source

_NAMES = {
    Timeframe.M1: "1 min",
    Timeframe.M5: "5 mins",
    Timeframe.M15: "15 mins",
    Timeframe.M30: "30 mins",
    Timeframe.D1: "1 day",
}
_DAYS_AT_ONCE = {Timeframe.M1: 1, Timeframe.D1: 250}
_WEEK = 5
_SECONDS = 60
_WITH_WAITING = 1800
_SAME_AGAIN = timedelta(seconds=15)
_NO_DATA = 162
_NOT_A_NUMBER = Decimal("NaN")


class Gateway(Protocol):
    """The part of `ib_async.IB` that is used here."""

    RaiseRequestErrors: bool

    def reqHistoricalDataAsync(
        self, contract: Contract, *details: Any, timeout: float
    ) -> Awaitable[list[BarData]]: ...


class IbkrHistory:
    adjustment = Adjustment.SPLIT
    symbols = Source.IBKR

    def __init__(
        self,
        gateway: Gateway,
        calendar: TradingCalendar,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        # Without this, the library reports an error or a timeout as an empty period.
        gateway.RaiseRequestErrors = True
        self._gateway = gateway
        self._calendar = calendar
        self._clock = clock
        self._sleep = sleep
        self._ten_minutes = RateLimit(60, timedelta(minutes=10), clock, sleep)
        self._two_seconds = RateLimit(5, timedelta(seconds=2), clock, sleep)
        self._asked: dict[tuple[object, ...], datetime] = {}

    def first_day(self, kind: Kind) -> date | None:
        """It depends on the instrument, and on the data that you pay for."""
        return None

    def newest(self, now: datetime) -> datetime:
        return now

    async def fetch(
        self, symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched:
        if timeframe not in _NAMES:
            raise HistoryError(
                "Hour bars of Interactive Brokers are not checked yet. Use 30 minutes instead."
            )
        if not symbol.isdigit():
            raise HistoryError("Interactive Brokers needs its contract number for this instrument.")
        bars: list[RawBar] = []
        originals = []
        sessions = self._calendar.sessions(start, end)
        for days in batched(sessions, _DAYS_AT_ONCE.get(timeframe, _WEEK), strict=False):
            answer = await self._ask(int(symbol), timeframe, days)
            originals.append((_as_text(answer), "json"))
            found = [self._bar(item, timeframe) for item in answer]
            # The source counts days in its own way, so it can also send bars before the period.
            bars.extend(bar for bar in found if days[0].opens <= bar.start < end)
        return Fetched(tuple(bars), tuple(originals))

    async def _ask(self, number: int, timeframe: Timeframe, days: tuple[Session, ...]) -> list[BarData]:
        details = (days[-1].closes, f"{len(days)} D", _NAMES[timeframe], "TRADES", True, 2)

        async def once() -> list[BarData]:
            await self._pace((number, *details))
            try:
                async with asyncio.timeout(_SECONDS):
                    contract = Contract(conId=number, exchange="SMART")
                    return list(await self._gateway.reqHistoricalDataAsync(contract, *details, timeout=0))
            except RequestError as error:
                if error.code == _NO_DATA and "no data" in error.message:
                    return []
                raise _translate(error) from error
            except OSError as error:  # also a timeout
                raise BrokerError(
                    "Interactive Brokers is not answering.",
                    action="Check that IB Gateway is running and logged in.",
                    code=ErrorCode.BROKER_DOWN,
                ) from error

        return await retry_read(once, timeout=_WITH_WAITING, sleep=self._sleep)

    async def _pace(self, question: tuple[object, ...]) -> None:
        now = self._clock.now()
        self._asked = {q: when for q, when in self._asked.items() if now - when < _SAME_AGAIN}
        if question in self._asked:
            await self._sleep((self._asked[question] + _SAME_AGAIN - now).total_seconds())
        await self._ten_minutes.wait()
        await self._two_seconds.wait()
        self._asked[question] = self._clock.now()

    def _bar(self, item: BarData, timeframe: Timeframe) -> RawBar:
        """A bar that fits no trading day keeps its odd time, so that the data checks refuse it."""
        values = (item.open, item.high, item.low, item.close, item.volume)
        numbers = tuple(_NOT_A_NUMBER if value is None else Decimal(value) for value in values)
        if isinstance(item.date, datetime):
            start = item.date.astimezone(UTC)
            session = self._calendar.session(start.date())
            times = session.bar_at(start, timeframe) if session else None
            return RawBar(start, times[1] if times else start, *numbers)
        session = self._calendar.session(item.date)
        if session is None:
            midnight = datetime.combine(item.date, time(), UTC)
            return RawBar(midnight, midnight, *numbers)
        return RawBar(session.opens, session.closes, *numbers)


def _translate(error: RequestError) -> BrokerError:
    if "pacing" in error.message.lower():
        return BrokerError(
            "Interactive Brokers received too many requests.",
            action="It is tried again automatically.",
            code=ErrorCode.BROKER_RATE_LIMIT,
        )
    return BrokerError(
        f"Interactive Brokers refused this question (code {error.code}).",
        action="Check the contract number and your market data permissions.",
        code=ErrorCode.BROKER_REJECTED,
    )


def _as_text(answer: list[BarData]) -> bytes:
    names = ("date", "open", "high", "low", "close", "volume", "average", "barCount")
    rows = [{name: str(getattr(item, name)) for name in names} for item in answer]
    return json.dumps(rows, indent=0).encode()
