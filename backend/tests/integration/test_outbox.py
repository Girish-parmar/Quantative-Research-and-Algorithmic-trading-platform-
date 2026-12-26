import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text

from quantdesk.core.bus import InMemoryBus
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.database import Database, OutboxPublisher, process_once, save_event
from quantdesk.core.events import Event, ProcessStarted


class Crash(Exception):
    """Stands for the process stopping at this point."""


def started(clock: SimulatedClock, process: str = "api") -> ProcessStarted:
    return ProcessStarted.create(clock, "trace", process=process, code_version="1")


async def save(database: Database, *events: Event) -> None:
    async with database.transaction() as session:
        for event in events:
            await save_event(session, event)


async def effects(database: Database) -> list[UUID]:
    async with database.transaction() as session:
        return list((await session.execute(text("select event_id from effects"))).scalars())


def counting_bus(database: Database) -> InMemoryBus:
    """A new bus has no memory, like a restarted process. Only the database can stop a repeat."""

    async def handler(event: ProcessStarted) -> None:
        async with database.transaction() as session:
            if await process_once(session, "counter", event):
                await session.execute(text("insert into effects values (:id)"), {"id": event.event_id})

    bus = InMemoryBus()
    bus.subscribe("counter", ProcessStarted, handler)
    return bus


async def test_a_crash_between_save_and_publish_loses_nothing(
    database: Database, clock: SimulatedClock
) -> None:
    event = started(clock)
    await save(database, event)
    # The process stops here. A new one starts and finds the event.
    assert await OutboxPublisher(database, counting_bus(database), clock).publish_pending() == 1
    assert await effects(database) == [event.event_id]
    assert await OutboxPublisher(database, counting_bus(database), clock).publish_pending() == 0


async def test_a_crash_after_publishing_repeats_the_event_without_a_second_effect(
    database: Database, clock: SimulatedClock
) -> None:
    class CrashingBus(InMemoryBus):
        async def publish(self, event: Event) -> None:
            await counting_bus(database).publish(event)
            raise Crash

    event = started(clock)
    await save(database, event)
    with pytest.raises(Crash):
        await OutboxPublisher(database, CrashingBus(), clock).publish_pending()
    assert await effects(database) == [event.event_id]
    assert await OutboxPublisher(database, counting_bus(database), clock).publish_pending() == 1
    assert await effects(database) == [event.event_id]


async def test_a_failed_change_saves_no_event(database: Database, clock: SimulatedClock) -> None:
    with pytest.raises(Crash):
        async with database.transaction() as session:
            await save_event(session, started(clock))
            raise Crash
    assert await OutboxPublisher(database, counting_bus(database), clock).publish_pending() == 0


async def test_a_failed_handler_leaves_no_half_finished_work(
    database: Database, clock: SimulatedClock
) -> None:
    event = started(clock)
    with pytest.raises(Crash):
        async with database.transaction() as session:
            assert await process_once(session, "counter", event)
            raise Crash
    await counting_bus(database).publish(event)
    assert await effects(database) == [event.event_id]


async def test_events_keep_their_order_and_stop_at_a_failure(
    database: Database, clock: SimulatedClock
) -> None:
    events, seen, broken = [started(clock, str(n)) for n in range(5)], list[str](), [True]

    async def handler(event: ProcessStarted) -> None:
        if event.process == "2" and broken[0]:
            raise Crash
        seen.append(event.process)

    bus = InMemoryBus()
    bus.subscribe("reader", ProcessStarted, handler)
    await save(database, *events)
    with pytest.raises(ExceptionGroup):
        await OutboxPublisher(database, bus, clock).publish_pending()
    assert seen == ["0", "1"]
    broken[0] = False
    assert await OutboxPublisher(database, bus, clock).publish_pending() == 3
    assert seen == ["0", "1", "2", "3", "4"]


async def test_two_handlers_at_the_same_moment_give_one_effect(
    database: Database, clock: SimulatedClock
) -> None:
    event = started(clock)
    await asyncio.gather(*(counting_bus(database).publish(event) for _ in range(8)))
    assert await effects(database) == [event.event_id]


async def test_two_publishers_at_the_same_moment_send_each_event_once(
    database: Database, clock: SimulatedClock
) -> None:
    sent = list[UUID]()

    async def handler(event: ProcessStarted) -> None:
        await asyncio.sleep(0.01)
        sent.append(event.event_id)

    bus = InMemoryBus()
    bus.subscribe("reader", ProcessStarted, handler)
    events = [started(clock) for _ in range(5)]
    await save(database, *events)
    counts = await asyncio.gather(
        *(OutboxPublisher(database, bus, clock).publish_pending() for _ in range(3))
    )
    assert sorted(counts) == [0, 0, 5]
    assert sent == [event.event_id for event in events]
