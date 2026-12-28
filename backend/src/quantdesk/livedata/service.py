"""Receives live prices, builds bars, notices gaps and fills them from history."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database, save_event
from quantdesk.core.domain import Bar, Quote, Timeframe, TradingCalendar
from quantdesk.core.errors import AppError
from quantdesk.core.ids import new_trace_id
from quantdesk.core.logging import log_event
from quantdesk.livedata.aggregator import InstrumentFeed
from quantdesk.livedata.models import BarClosed, Beat, LivePrice, PriceEvent, PriceStatus, Trade, WatchedPrice
from quantdesk.livedata.ports import MinuteHistory, PriceSource
from quantdesk.livedata.repository import LiveRepository
from quantdesk.livedata.staleness import judge, require_fresh

_LOGGER = logging.getLogger(__name__)
_SAVE_EVERY = timedelta(seconds=1)
_LOOK_FOR_NEW_EVERY = timedelta(seconds=5)
_FILL_EVERY = timedelta(seconds=30)
_GRACE = timedelta(seconds=2)
_SILENCE = 15
"""Seconds without any message, not even a beat. Then the connection counts as lost."""
_LONGEST_WAIT = 60
_IDLE = 5
_LONGEST_FILL = 3
"""Seconds. New prices wait meanwhile, so it is shorter than the age limit of a price."""


class LiveDataService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        calendar: TradingCalendar,
        max_age: timedelta,
        history: MinuteHistory,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        grace: timedelta = _GRACE,
    ) -> None:
        self._database = database
        self._clock = clock
        self._calendar = calendar
        self._max_age = max_age
        self._history = history
        self._sleep = sleep
        self._grace = grace
        """Trades can arrive a little late, so a bar waits this long before it is finished."""
        self._feeds: dict[UUID, InstrumentFeed] = {}
        self._prices: dict[UUID, LivePrice] = {}
        self._quoted_at: dict[UUID, datetime] = {}
        self._traded_at: dict[UUID, datetime] = {}
        self._heard = False

    # ---- for every process ----

    async def watch(self, instrument_id: UUID) -> None:
        async with self._database.transaction() as session:
            await LiveRepository(session).watch(instrument_id)

    async def unwatch(self, instrument_id: UUID) -> None:
        async with self._database.transaction() as session:
            await LiveRepository(session).unwatch(instrument_id)

    async def prices(self) -> list[WatchedPrice]:
        async with self._database.transaction() as session:
            found = await LiveRepository(session).prices()
        return [WatchedPrice(key, price, self._judge(price)) for key, price in found.items()]

    async def price_for_entry(self, instrument_id: UUID) -> LivePrice:
        async with self._database.transaction() as session:
            price = await LiveRepository(session).price(instrument_id)
        return require_fresh(price, self._judge(price))

    def _judge(self, price: LivePrice | None) -> PriceStatus:
        now = self._clock.now()
        return judge(price, now, self._max_age, is_open=self._calendar.is_open(now))

    async def bars(
        self, instrument_id: UUID, timeframe: Timeframe, start: datetime, end: datetime, *, as_of: datetime
    ) -> Sequence[Bar]:
        async with self._database.transaction() as session:
            return await LiveRepository(session).bars(instrument_id, timeframe, start, end, as_of)

    # ---- for the market data process ----

    async def run(self, source: PriceSource) -> None:
        """Connect again and again, until it is cancelled."""
        failures = 0
        while True:
            try:
                await self.run_once(source)
                failures, wait = 0, _IDLE
            except Exception:
                failures = 1 if self._heard else failures + 1
                wait = min(2**failures, _LONGEST_WAIT)
                _LOGGER.exception("livedata.lost", extra={"fields": {"source": source.name}})
            await self._sleep(wait)

    async def run_once(self, source: PriceSource) -> None:
        """One connection. It ends when it is lost, or when an instrument was added to the list."""
        self._heard = False
        ids = await self._watched()
        if ids:
            async with aclosing(source.stream(ids)) as events:
                await self._listen(events, ids)

    async def _listen(self, events: AsyncGenerator[PriceEvent], ids: Sequence[UUID]) -> None:
        save_at = look_at = fill_at = self._clock.now()
        while (event := await self._next(events)) is not None:
            now = self._clock.now()
            if not self._heard:
                await self._connected(ids, now)
                self._heard = True
                save_at, look_at = now + _SAVE_EVERY, now + _LOOK_FOR_NEW_EVERY
            self._take(event)
            await self._finish_bars(now)
            if now >= fill_at and self._due_gaps(now):
                await self.fill_gaps()
                fill_at = now + _FILL_EVERY
            if now >= save_at:
                await self.save_prices()
                save_at = now + _SAVE_EVERY
            if now >= look_at:
                look_at = now + _LOOK_FOR_NEW_EVERY
                if not set(await self._watched()) <= set(ids):
                    break
        await self.save_prices()

    async def _next(self, events: AsyncGenerator[PriceEvent]) -> PriceEvent | None:
        async with asyncio.timeout(_SILENCE):
            return await anext(events, None)

    async def _watched(self) -> list[UUID]:
        async with self._database.transaction() as session:
            return list(await LiveRepository(session).prices())

    async def _connected(self, ids: Sequence[UUID], now: datetime) -> None:
        """Begin again from the saved bars, so a reconnect and a restart are the same thing."""
        self._feeds.clear()
        for instrument_id in ids:
            feed = InstrumentFeed(instrument_id, self._calendar)
            if session := self._calendar.session(now.date()):
                feed.remember(await self.bars(instrument_id, Timeframe.M1, session.opens, now, as_of=now))
            feed.open_gap(feed.complete_until, now=now)
            self._feeds[instrument_id] = feed

    def _take(self, event: PriceEvent) -> None:
        if isinstance(event, Beat) or event.instrument_id not in self._feeds:
            return
        if isinstance(event, Quote):
            self._take_quote(event)
        else:
            self._feeds[event.instrument_id].trade(event)
            self._take_trade(event)

    def _take_quote(self, quote: Quote) -> None:
        key = quote.instrument_id
        if quote.quoted_at < self._quoted_at.get(key, quote.quoted_at):
            return
        self._quoted_at[key] = quote.quoted_at
        old = self._prices.get(key)
        self._prices[key] = LivePrice(
            instrument_id=key,
            bid=quote.bid,
            ask=quote.ask,
            bid_size=quote.bid_size,
            ask_size=quote.ask_size,
            last=old.last if old else None,
            priced_at=quote.quoted_at,
            received_at=quote.available_at,
            gap_since=None,
        )

    def _take_trade(self, trade: Trade) -> None:
        key, at = trade.instrument_id, trade.traded_at
        if at < self._traded_at.get(key, at):
            return
        self._traded_at[key] = at
        old = self._prices.get(key)
        if old is None or key not in self._quoted_at:
            nothing = (None, None, None, None)
            self._prices[key] = LivePrice(key, *nothing, trade.price, at, trade.received_at, None)
        else:
            self._prices[key] = replace(old, last=trade.price)

    async def _finish_bars(self, now: datetime) -> None:
        done = [item for feed in self._feeds.values() for item in feed.close(now - self._grace, now=now)]
        if done:
            await self._save_bars(done)

    async def _save_bars(self, bars: Sequence[tuple[Timeframe, Bar]]) -> None:
        """The bars and their events are saved together, or not at all."""
        trace_id = new_trace_id(self._clock)
        async with self._database.transaction() as session:
            for timeframe, bar in await LiveRepository(session).add_bars(bars):
                event = BarClosed.create(
                    self._clock,
                    trace_id,
                    instrument_id=bar.instrument_id,
                    timeframe=timeframe.value,
                    start=bar.start,
                    end=bar.end,
                    available_at=bar.available_at,
                )
                await save_event(session, event)

    def _due_gaps(self, now: datetime) -> list[tuple[UUID, InstrumentFeed, tuple[datetime, datetime]]]:
        """The gaps whose last minute is over."""
        gaps = [(key, feed, feed.gap) for key, feed in self._feeds.items() if feed.gap is not None]
        return [(key, feed, gap) for key, feed, gap in gaps if gap[1] <= now - self._grace]

    async def fill_gaps(self) -> None:
        """A gap that cannot be filled stays, and keeps blocking new entries."""
        limit = asyncio.get_running_loop().time() + _LONGEST_FILL
        for key, feed, (start, end) in self._due_gaps(self._clock.now()):
            try:
                async with asyncio.timeout_at(limit):
                    found = await self._history.minutes(key, start, end)
            except (AppError, TimeoutError) as error:
                log_event(_LOGGER, logging.WARNING, "livedata.gap_not_filled", problem=str(error))
                continue
            if found is not None:
                await self._save_bars(feed.fill(found, now=self._clock.now()))
        await self.save_prices()

    async def save_prices(self) -> None:
        async with self._database.transaction() as session:
            repository = LiveRepository(session)
            for key, price in self._prices.items():
                feed = self._feeds.get(key)
                gap = feed.gap if feed else None
                await repository.save_price(replace(price, gap_since=gap[0] if gap else None))
