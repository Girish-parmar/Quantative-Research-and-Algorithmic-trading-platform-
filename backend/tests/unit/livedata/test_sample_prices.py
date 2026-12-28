from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

from live_samples import CALENDAR, OPEN, QQQ, SECOND, SESSION, SPY, SavedMinutes, minutes

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Quote, Timeframe
from quantdesk.livedata.aggregator import InstrumentFeed
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.providers.replay import SamplePrices

HISTORY = minutes(SPY, 1)


async def play(start: datetime, seconds: int, ids: list[UUID]) -> list[tuple[datetime, PriceEvent]]:
    clock, found = SimulatedClock(start), []

    async def sleep(wait: float) -> None:
        clock.move_to(clock.now() + timedelta(seconds=wait))

    source = SamplePrices(SavedMinutes(*HISTORY), clock, sleep=sleep)
    async with aclosing(source.stream(ids)) as events:
        async for event in events:
            if clock.now() >= start + timedelta(seconds=seconds):
                break
            found.append((clock.now(), event))
    return found


async def test_live_prices_give_the_same_bars_as_the_past() -> None:
    feed, built = InstrumentFeed(SPY, CALENDAR), list[Bar]()
    for now, event in await play(OPEN - SECOND, 5 * 60 + 5, [SPY]):
        if isinstance(event, Trade):
            feed.trade(event)
        built += [bar for timeframe, bar in feed.close(now, now=now) if timeframe is Timeframe.M1]
    assert built == HISTORY[:5]


async def test_nothing_of_the_future_is_shown() -> None:
    for now, event in await play(OPEN + timedelta(seconds=90), 100, [SPY]):
        if isinstance(event, Trade):
            assert OPEN + timedelta(seconds=90) < event.traded_at <= now
            assert event.received_at == now


async def test_there_is_a_fresh_bid_and_ask_every_second() -> None:
    found = await play(OPEN, 60, [SPY])
    quotes = [event for _, event in found if isinstance(event, Quote)]
    assert [quote.quoted_at for quote in quotes] == [OPEN + SECOND * number for number in range(60)]
    for quote in quotes:
        assert quote.bid is not None and quote.ask is not None and quote.middle is not None
        assert D("0.01") <= quote.ask - quote.bid <= quote.ask / 1000
        assert HISTORY[0].low - 1 < quote.middle < HISTORY[0].high + 1


async def test_a_closed_market_and_an_unknown_instrument_only_give_a_beat() -> None:
    night = datetime(2024, 11, 30, 3, 0, tzinfo=UTC)
    assert {type(event) for _, event in await play(night, 5, [SPY])} == {Beat}
    evening = await play(SESSION.closes - 3 * SECOND, 8, [SPY])
    offers = [now for now, event in evening if isinstance(event, Quote)]
    assert offers == [SESSION.closes - SECOND * number for number in (3, 2, 1)]
    assert {type(event) for _, event in await play(OPEN, 5, [QQQ])} == {Beat}
