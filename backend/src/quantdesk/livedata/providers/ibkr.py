"""Live prices from Interactive Brokers, through IB Gateway.

Checked on 2026-12-27 (older official pages; the newer site refuses automatic reading):
- https://interactivebrokers.github.io/tws-api/market_data.html (100 instruments at once)
- https://interactivebrokers.github.io/tws-api/market_data_type.html (live, frozen and delayed prices)
- https://interactivebrokers.github.io/tws-api/tick_types.html
- https://interactivebrokers.github.io/tws-api/message_codes.html

Quotes come without a time, so the time of their arrival is used. Sizes are read as they are: in some
places they are written as lots of 100 shares, so there can be more to trade than shown, never less.
Trades are only used for futures, because the unit of share trades is UNVERIFIED (U-017).
"""

import asyncio
import logging
import math
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Sequence
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from ib_async import IB, Contract, Ticker

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Quote
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.livedata.models import Beat, PriceEvent, Trade

_LOGGER = logging.getLogger(__name__)
_LIVE = 1
_TRADES = "233"
"""Asks for each trade with its price and size."""
_TRADE = 48
_ENDS = {
    1100: "IB Gateway lost its connection to Interactive Brokers.",
    2110: "IB Gateway lost its connection to Interactive Brokers.",
    2103: "Interactive Brokers lost its source of prices.",
    10197: "You are logged in somewhere else too. Only one of the two gets prices.",
}
_NO_DATA = {200, 354, 10089, 10090, 10167, 10168, 10186}


class InstrumentBook(Protocol):
    async def get(self, instrument_id: UUID) -> Instrument: ...


class ContractBook(Protocol):
    async def of(self, ib: IB, instrument_id: UUID) -> Contract: ...


def _down(text: str) -> BrokerError:
    return BrokerError(text, action="It is tried again automatically.", code=ErrorCode.BROKER_DOWN)


class IbkrPrices:
    name = "ibkr"

    def __init__(
        self,
        reach: Callable[[], Awaitable[IB]],
        contracts: ContractBook,
        items: InstrumentBook,
        clock: Clock,
        *,
        silence: float = 1,
    ) -> None:
        self._reach = reach
        self._contracts = contracts
        self._items = items
        self._clock = clock
        self._silence = silence

    async def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        try:
            ib = await self._reach()
        except OSError as error:
            raise _down("IB Gateway does not answer.") from error
        waiting: asyncio.Queue[PriceEvent | BrokerError] = asyncio.Queue()
        tickers: dict[int, tuple[UUID, bool]] = {}

        def on_prices(changed: Iterable[Ticker]) -> None:
            for ticker in changed:
                if id(ticker) in tickers:
                    for event in self._read(ticker, *tickers[id(ticker)]):
                        waiting.put_nowait(event)

        def on_error(_: int, code: int, *__: object) -> None:
            if code in _ENDS:
                waiting.put_nowait(_down(_ENDS[code]))
            elif code in _NO_DATA:
                _LOGGER.warning("prices.not_in_your_plan", extra={"code": code})

        def on_end() -> None:
            waiting.put_nowait(_down("The connection to IB Gateway was lost."))

        ib.pendingTickersEvent += on_prices
        ib.errorEvent += on_error
        ib.disconnectedEvent += on_end
        try:
            ib.reqMarketDataType(_LIVE)
            for instrument_id in instrument_ids:
                contract = await self._contracts.of(ib, instrument_id)
                is_future = (await self._items.get(instrument_id)).kind is Kind.FUTURE
                ticker = ib.reqMktData(contract, _TRADES if is_future else "")
                tickers[id(ticker)] = instrument_id, is_future
            while True:
                yield Beat()
                try:
                    async with asyncio.timeout(self._silence):
                        event = await waiting.get()
                except TimeoutError:
                    continue  # nobody trades, but the connection is there
                if isinstance(event, BrokerError):
                    raise event
                yield event
        except OSError as error:
            raise _down("The connection to IB Gateway was lost.") from error
        finally:
            ib.pendingTickersEvent -= on_prices
            ib.errorEvent -= on_error
            ib.disconnectedEvent -= on_end
            ib.disconnect()

    def _read(self, ticker: Ticker, instrument_id: UUID, is_future: bool) -> list[PriceEvent]:
        """Delayed and frozen prices are no live prices."""
        if ticker.marketDataType not in {None, _LIVE}:
            return []
        now = self._clock.now()
        found: list[PriceEvent] = []
        for tick in ticker.ticks if is_future else ():
            price, size = _number(tick.price), _number(tick.size)
            if tick.tickType == _TRADE and price and size:
                found.append(Trade(instrument_id, price, size, now, now))
        bid, ask = _number(ticker.bid), _number(ticker.ask)
        sizes = _number(ticker.bidSize) if bid else None, _number(ticker.askSize) if ask else None
        if bid or ask:
            found.append(Quote(instrument_id, bid, ask, *sizes, now, now))
        return found


def _number(value: object) -> Decimal | None:
    """They write -1 or nothing where nobody offers."""
    if not isinstance(value, int | float) or not math.isfinite(value) or value <= 0:
        return None
    return Decimal(str(value))
