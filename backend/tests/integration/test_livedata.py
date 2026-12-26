import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

import httpx
import pytest
from integration_helpers import add_share, browser, sign_in
from live_samples import CALENDAR, MINUTE, NOT_STARTED, OPEN, SECOND, SESSION, SavedMinutes, combined, minutes
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, RecentMinutes
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Quote, Timeframe
from quantdesk.core.errors import BrokerError
from quantdesk.history.providers.alpaca import AlpacaHistory
from quantdesk.livedata.errors import UnusablePriceError
from quantdesk.livedata.models import Beat, PriceEvent, PriceStatus, Trade
from quantdesk.livedata.providers.replay import Replay
from quantdesk.livedata.service import LiveDataService


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOT_STARTED)


@pytest.fixture
async def spy(container: Container) -> UUID:
    return await add_share(container, "SPY", "etf")


def service(container: Container, saved: SavedMinutes) -> LiveDataService:
    async def no_wait(_: float) -> None: ...

    return LiveDataService(
        container.database,
        container.clock,
        CALENDAR,
        container.max_price_age,
        saved,
        sleep=no_wait,
        grace=0 * SECOND,
    )


class Breaking:
    """Replays a morning, but the connection is lost between two moments."""

    name = "breaking"

    def __init__(self, replay: Replay, clock: SimulatedClock, lost_at: datetime, back_at: datetime) -> None:
        self.replay, self.clock, self.lost_at, self.back_at = replay, clock, lost_at, back_at
        self.connections = 0

    async def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        self.connections += 1
        if self.connections == 2:
            self.clock.move_to(self.back_at)
        async for event in self.replay.stream(instrument_ids, since=self.clock.now()):
            if self.connections == 1 and self.clock.now() >= self.lost_at:
                raise BrokerError("The connection was lost.")
            yield event


async def bars(live: LiveDataService, instrument_id: UUID, timeframe: Timeframe) -> list[Bar]:
    return list(
        await live.bars(instrument_id, timeframe, SESSION.opens, SESSION.closes, as_of=SESSION.closes)
    )


async def test_replay_through_the_whole_service_gives_the_same_bars(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    history = minutes(spy)
    saved = SavedMinutes(*history)
    live = service(container, saved)
    await live.watch(spy)
    await live.run_once(Replay(saved, clock, SESSION.opens, SESSION.closes))
    assert await bars(live, spy, Timeframe.M1) == history
    assert await bars(live, spy, Timeframe.H1) == combined(history, Timeframe.H1)


async def test_a_reconnect_fills_the_gap_from_history(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    history = minutes(spy)
    saved = SavedMinutes(*history)
    live = service(container, saved)
    await live.watch(spy)
    lost_at, back_at = OPEN + 30 * MINUTE + 20 * SECOND, OPEN + 42 * MINUTE + 10 * SECOND
    source = Breaking(Replay(saved, clock, SESSION.opens, SESSION.closes), clock, lost_at, back_at)
    with pytest.raises(BrokerError):
        await live.run_once(source)
    assert len(await bars(live, spy, Timeframe.M1)) == 30
    await live.run_once(source)
    found = await bars(live, spy, Timeframe.M1)
    assert [replace(bar, available_at=bar.end) for bar in found] == history
    assert found[29].available_at == found[29].end
    assert all(bar.available_at >= back_at for bar in found[30:43])  # nobody knew them during the break
    assert [replace(b, available_at=b.end) for b in await bars(live, spy, Timeframe.M5)] == combined(
        history, Timeframe.M5
    )
    asked = [period for period in saved.asked if period[0] == OPEN + 30 * MINUTE]
    assert (OPEN + 30 * MINUTE, OPEN + 43 * MINUTE) in asked


async def test_a_gap_that_cannot_be_filled_yet_blocks_new_entries(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    clock.move_to(OPEN + 10 * MINUTE + 5 * SECOND)
    saved = SavedMinutes(*minutes(spy))
    saved.ready = False
    live = service(container, saved)
    await live.watch(spy)
    now = clock.now()
    quote = Quote(spy, D("600.10"), D("600.12"), D(1), D(1), now, now)

    async def one() -> AsyncGenerator[PriceEvent]:
        yield quote
        clock.advance(MINUTE)
        yield replace(quote, quoted_at=clock.now(), available_at=clock.now())

    await live.run_once(Given(one()))
    (price,) = await live.prices()
    assert price.status is PriceStatus.GAP
    with pytest.raises(UnusablePriceError):
        await live.price_for_entry(spy)
    saved.ready = True
    await live.fill_gaps()
    await live.save_prices()
    assert (await live.price_for_entry(spy)).bid == D("600.10")
    assert len(await bars(live, spy, Timeframe.M1)) == 11


async def test_a_second_break_makes_the_gap_longer(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    history = minutes(spy)
    saved = SavedMinutes(*history)
    live = service(container, SavedMinutes())
    await live.watch(spy)
    await live.run_once(Replay(saved, clock, SESSION.opens, OPEN + 3 * MINUTE))
    late = SavedMinutes(*history)
    late.ready = False
    live = service(container, late)
    for lost, back in ((5, 8), (12, 20)):  # nothing could be filled between the two breaks
        clock.move_to(OPEN + lost * MINUTE)
        await live.run_once(Replay(saved, clock, clock.now(), OPEN + back * MINUTE))
    assert len(await bars(live, spy, Timeframe.M1)) == 3
    late.ready = True
    await live.fill_gaps()
    found = await bars(live, spy, Timeframe.M1)
    assert [replace(bar, available_at=bar.end) for bar in found] == history[:20]
    fives = await bars(live, spy, Timeframe.M5)
    assert [replace(bar, available_at=bar.end) for bar in fives] == combined(history[:20], Timeframe.M5)


async def test_a_new_trade_does_not_make_an_old_quote_fresh(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    clock.move_to(OPEN)
    live = service(container, SavedMinutes())
    await live.watch(spy)

    async def events() -> AsyncGenerator[PriceEvent]:
        yield Quote(spy, D("600.10"), D("600.12"), D(1), D(1), clock.now(), clock.now())
        clock.advance(MINUTE)
        yield Trade(spy, D("600.11"), D(1), clock.now(), clock.now())

    await live.run_once(Given(events()))
    (price,) = await live.prices()
    assert price.status is PriceStatus.STALE


async def test_it_connects_again_after_a_break_and_notices_new_instruments(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    waits: list[float] = []
    asked: list[Sequence[UUID]] = []
    other = await add_share(container, "QQQ", "etf")

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 5:
            raise asyncio.CancelledError

    class Flaky:
        name = "flaky"

        async def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
            asked.append(instrument_ids)
            if len(asked) <= 3:
                raise BrokerError("No connection.")
            for _ in range(100):
                yield Beat()
                clock.advance(SECOND)
                if len(asked) == 4:
                    await live.watch(other)

    live = LiveDataService(
        container.database, clock, CALENDAR, container.max_price_age, SavedMinutes(), sleep=sleep
    )
    await live.watch(spy)
    with pytest.raises(asyncio.CancelledError):
        await live.run(Flaky())
    assert waits == [2, 4, 8, 5, 5]  # longer each time, until it works again
    assert set(asked[3]) == {spy}
    assert set(asked[4]) == {spy, other}
    assert clock.now() < NOT_STARTED + 120 * SECOND  # it did not wait for the end of the connection


async def test_a_gap_is_filled_from_the_history_source(container: Container, spy: UUID) -> None:
    clock = SimulatedClock(OPEN + 30 * MINUTE)
    answers = httpx.MockTransport(lambda request: httpx.Response(200, content=reply(request)))

    def reply(_: httpx.Request) -> bytes:
        bar = {"t": "2024-11-29T14:31:00Z", "o": 1, "h": 2, "l": 1, "c": 2, "v": 5}
        return json.dumps({"bars": {"SPY": [bar]}, "next_page_token": None}).encode()

    async def keys() -> tuple[str, str]:
        return "key", "secret"

    async with httpx.AsyncClient(transport=answers) as client:
        source = AlpacaHistory(client, keys, CALENDAR, clock)
        recent = RecentMinutes(source, container.instruments, clock)
        assert await recent.minutes(spy, OPEN, OPEN + 20 * MINUTE) is None  # too new for this source
        found = await recent.minutes(spy, OPEN, OPEN + 10 * MINUTE)
    assert found is not None
    assert [(bar.instrument_id, bar.start, bar.close) for bar in found] == [(spy, OPEN + MINUTE, D(2))]


class Given:
    name = "given"

    def __init__(self, events: AsyncGenerator[PriceEvent]) -> None:
        self.events = events

    def stream(self, instrument_ids: Sequence[UUID]) -> AsyncGenerator[PriceEvent]:
        return self.events


async def test_a_price_gets_stale_by_itself_and_blocks_new_entries(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    clock.move_to(OPEN)
    live = service(container, SavedMinutes())
    await live.watch(spy)

    async def one() -> AsyncGenerator[PriceEvent]:
        yield Quote(spy, D("600.10"), D("600.12"), D(1), D(1), clock.now(), clock.now())

    await live.run_once(Given(one()))
    await live.fill_gaps()
    clock.move_to(OPEN + MINUTE)
    await live.fill_gaps()
    clock2 = clock.now()
    now_quote = Quote(spy, D("600.20"), D("600.22"), D(1), D(1), clock2, clock2)

    async def two() -> AsyncGenerator[PriceEvent]:
        yield now_quote

    await live.run_once(Given(two()))
    clock.advance(MINUTE)
    await live.fill_gaps()
    (price,) = await container.livedata.prices()  # another process reads the same table
    assert price.status is PriceStatus.STALE
    with pytest.raises(UnusablePriceError):
        await container.livedata.price_for_entry(spy)


async def test_an_older_quote_never_replaces_a_newer_one(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    clock.move_to(OPEN + SECOND)
    live = service(container, SavedMinutes())
    await live.watch(spy)
    new = Quote(spy, D("600.10"), D("600.12"), D(1), D(1), OPEN + SECOND, OPEN + SECOND)

    async def events() -> AsyncGenerator[PriceEvent]:
        yield new
        yield replace(new, bid=D("599"), quoted_at=OPEN)
        yield Trade(spy, D("600.11"), D(1), OPEN + SECOND, OPEN + SECOND)
        yield Trade(spy, D("1"), D(1), OPEN, OPEN + SECOND)
        yield Beat()

    await live.run_once(Given(events()))
    (price,) = await live.prices()
    assert price.price is not None
    assert (price.price.bid, price.price.last) == (D("600.10"), D("600.11"))


async def test_finished_bars_are_announced_with_the_saved_bar(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    history = minutes(spy)
    live = service(container, SavedMinutes(*history))
    await live.watch(spy)
    await live.run_once(Replay(SavedMinutes(*history[:5]), clock, SESSION.opens, OPEN + 5 * MINUTE))
    async with container.database.transaction() as session:
        names = (await session.scalars(text("select name from outbox order by id"))).all()
    assert names.count("livedata.bar_closed") == 6  # five minutes and one bar of five minutes


async def test_a_restart_continues_without_double_or_lost_bars(
    container: Container, clock: SimulatedClock, spy: UUID
) -> None:
    history = minutes(spy)
    saved = SavedMinutes(*history)
    first = service(container, saved)
    await first.watch(spy)
    await first.run_once(Replay(saved, clock, SESSION.opens, OPEN + 12 * MINUTE))
    clock.move_to(OPEN + 20 * MINUTE + 30 * SECOND)
    second = service(container, saved)
    await second.run_once(Replay(saved, clock, clock.now(), SESSION.closes))
    found = await bars(second, spy, Timeframe.M5)
    assert [replace(bar, available_at=bar.end) for bar in found] == combined(history, Timeframe.M5)


async def test_the_app_cannot_change_a_finished_bar(container: Container) -> None:
    for command in ("update live_bars set close = 1", "delete from live_bars"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(command))


async def test_live_prices_through_the_web(container: Container, clock: SimulatedClock, spy: UUID) -> None:
    clock.move_to(OPEN - SECOND)
    async with browser(create_app(container)) as client:
        owner = (await container.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, owner))
        assert (await client.put(f"/api/v1/live/{spy}")).status_code == 200
        reply = await client.get("/api/v1/live")
        assert reply.status_code == 200, reply.text
        (row,) = reply.json()
        assert (row["instrument_id"], row["status"], row["bid"]) == (str(spy), "missing", None)
        await container.livedata.run_once(
            Replay(SavedMinutes(*minutes(spy)[:3]), clock, OPEN, OPEN + 4 * MINUTE)
        )
        (row,) = (await client.get("/api/v1/live")).json()
        assert row["last"] == str(minutes(spy)[2].close)
        assert row["priced_at"] is not None
        query = {"timeframe": "1m", "start": OPEN.isoformat(), "end": SESSION.closes.isoformat()}
        assert len((await client.get(f"/api/v1/live/{spy}/bars", params=query)).json()) == 3
        assert (await client.delete(f"/api/v1/live/{spy}")).status_code == 200
        assert (await client.get("/api/v1/live")).json() == []


async def test_the_age_limit_comes_from_the_owners_file(container: Container) -> None:
    assert container.max_price_age == timedelta(seconds=5)
    assert datetime(2024, 11, 29, 14, 30, tzinfo=UTC) == OPEN
