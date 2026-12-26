from datetime import timedelta

import pytest
from redis.asyncio import Redis

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.events import Event, ProcessStarted, UnknownEventError
from quantdesk.core.redis_bus import STREAM, RedisBus

NOW = timedelta(0)


def started(clock: SimulatedClock, process: str = "api") -> ProcessStarted:
    return ProcessStarted.create(clock, "trace", process=process, code_version="1")


def reading_bus(redis: Redis, seen: list[Event], broken: list[bool], name: str = "reader") -> RedisBus:
    async def handler(event: ProcessStarted) -> None:
        if broken[0]:
            raise RuntimeError("no")
        seen.append(event)

    bus = RedisBus(redis, retry_after=NOW)
    bus.subscribe(name, ProcessStarted, handler)
    return bus


async def test_an_event_reaches_another_process_even_if_it_starts_later(
    redis: Redis, clock: SimulatedClock
) -> None:
    events, seen = [started(clock, "a"), started(clock, "b")], list[Event]()
    for event in events:
        await RedisBus(redis).publish(event)
    bus = reading_bus(redis, seen, [False])
    assert await bus.poll() == 2
    assert seen == events
    assert await bus.poll() == 0


async def test_every_handler_name_gets_the_event_but_copies_share_the_work(
    redis: Redis, clock: SimulatedClock
) -> None:
    first, copy, other = list[Event](), list[Event](), list[Event]()
    buses = [
        reading_bus(redis, first, [False]),
        reading_bus(redis, copy, [False]),
        reading_bus(redis, other, [False], "other"),
    ]
    event = started(clock)
    await RedisBus(redis).publish(event)
    for bus in buses:
        await bus.poll()
    assert first + copy == [event]
    assert other == [event]


async def test_a_failed_or_stopped_handler_gets_the_event_again(redis: Redis, clock: SimulatedClock) -> None:
    seen = list[Event]()
    event = started(clock)
    await RedisBus(redis).publish(event)
    with pytest.raises(ExceptionGroup):
        await reading_bus(redis, seen, [True]).poll()
    # The first process is gone; its replacement takes over the unfinished event.
    assert await reading_bus(redis, seen, [False]).poll() == 1
    assert seen == [event]


async def test_unfinished_work_is_not_taken_from_a_handler_that_is_still_busy(
    redis: Redis, clock: SimulatedClock
) -> None:
    await RedisBus(redis).publish(started(clock))
    with pytest.raises(ExceptionGroup):
        await reading_bus(redis, [], [True]).poll()
    patient = RedisBus(redis, retry_after=timedelta(minutes=1))
    seen = list[Event]()

    async def handler(event: ProcessStarted) -> None:
        seen.append(event)

    patient.subscribe("reader", ProcessStarted, handler)
    assert await patient.poll() == 0
    assert seen == []


async def test_a_broken_message_is_reported_and_kept(redis: Redis) -> None:
    await redis.xadd(STREAM, {"name": ProcessStarted.name, "event": "{}"})
    await redis.xadd(STREAM, {"name": "someone.elses_event", "event": "{}"})
    bus = reading_bus(redis, [], [False])
    with pytest.raises(ExceptionGroup) as caught:
        await bus.poll()
    assert len(caught.value.exceptions) == 1
    assert not caught.group_contains(UnknownEventError)
    groups = await redis.xinfo_groups(STREAM)
    assert groups[0]["pending"] == 1


async def test_the_bus_recovers_when_redis_lost_its_data(redis: Redis, clock: SimulatedClock) -> None:
    seen = list[Event]()
    bus = reading_bus(redis, seen, [False])
    assert await bus.poll() == 0
    await redis.flushall()
    event = started(clock)
    await RedisBus(redis).publish(event)
    assert await bus.poll() == 1
    assert seen == [event]
