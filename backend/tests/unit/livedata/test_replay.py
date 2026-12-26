from live_samples import CALENDAR, NOT_STARTED, QQQ, SESSION, SPY, SavedMinutes, combined, minutes

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.livedata.aggregator import LIVE_TIMEFRAMES, InstrumentFeed
from quantdesk.livedata.models import Trade
from quantdesk.livedata.providers.replay import Replay


async def play() -> tuple[dict[Timeframe, list[Bar]], list[Bar]]:
    clock = SimulatedClock(NOT_STARTED)
    history = [*minutes(SPY, 1), *minutes(QQQ, 2)]
    source = Replay(SavedMinutes(*history), clock, SESSION.opens, SESSION.closes)
    feeds = {key: InstrumentFeed(key, CALENDAR) for key in (SPY, QQQ)}
    built: dict[Timeframe, list[Bar]] = {timeframe: [] for timeframe in LIVE_TIMEFRAMES}
    before = clock.now()
    async for event in source.stream([SPY, QQQ]):
        assert before <= clock.now()  # time never runs backwards
        before = clock.now()
        if isinstance(event, Trade):
            assert event.received_at == clock.now()
            feeds[event.instrument_id].trade(event)
        for feed in feeds.values():
            for timeframe, bar in feed.close(clock.now(), now=clock.now()):
                built[timeframe].append(bar)
    return built, history


async def test_replay_gives_the_same_bars_as_history() -> None:
    built, history = await play()
    for instrument_id in (SPY, QQQ):
        own = [bar for bar in history if bar.instrument_id == instrument_id]
        for timeframe in LIVE_TIMEFRAMES:
            found = [bar for bar in built[timeframe] if bar.instrument_id == instrument_id]
            assert found == combined(own, timeframe), timeframe


async def test_replay_is_the_same_on_every_run() -> None:
    assert await play() == await play()
