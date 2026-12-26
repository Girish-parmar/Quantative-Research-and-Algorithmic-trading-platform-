from datetime import UTC, datetime
from decimal import Decimal
from typing import ClassVar

import pytest
from pydantic import ValidationError

from quantdesk.core.bus import InMemoryBus
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.events import Event, ProcessStarted, UnknownEventError, event_from_json, event_types

CLOCK = SimulatedClock(datetime(2025, 1, 2, 14, 30, tzinfo=UTC))


class PriceSeen(Event):
    name: ClassVar[str] = "test.price_seen"
    price: Decimal


def price(value: str = "10.10") -> PriceSeen:
    return PriceSeen.create(CLOCK, "trace", price=Decimal(value))


def test_an_event_survives_json_exactly() -> None:
    event = price("10.10")
    copy = event_from_json(event.name, event.to_json())
    assert copy == event
    assert isinstance(copy, PriceSeen)
    assert str(copy.price) == "10.10"


def test_bad_events_are_refused() -> None:
    with pytest.raises(UnknownEventError):
        event_from_json("no.such_event", "{}")
    with pytest.raises(ValidationError):
        event_from_json("test.price_seen", price().to_json().replace('"trace_id"', '"surprise"'))
    with pytest.raises(ValidationError):
        PriceSeen.create(CLOCK, "trace", price=0.1)
    with pytest.raises(ValidationError):
        price().price = Decimal(1)


def test_two_events_cannot_share_a_name() -> None:
    with pytest.raises(ValueError, match=r"test\.price_seen"):

        class Copy(Event):
            name: ClassVar[str] = "test.price_seen"

    assert event_types()["test.price_seen"] is PriceSeen


async def test_bus_delivers_only_the_right_type_and_only_once() -> None:
    bus, seen = InMemoryBus(), list[Event]()

    async def handler(event: PriceSeen) -> None:
        seen.append(event)

    bus.subscribe("reader", PriceSeen, handler)
    event = price()
    await bus.publish(event)
    await bus.publish(event)
    await bus.publish(ProcessStarted.create(CLOCK, "trace", process="api", code_version="1"))
    assert seen == [event]


async def test_a_failing_handler_is_reported_and_can_try_again() -> None:
    bus, seen, broken = InMemoryBus(), list[Event](), [True]

    async def unstable(event: PriceSeen) -> None:
        if broken[0]:
            raise RuntimeError("no")
        seen.append(event)

    async def steady(event: PriceSeen) -> None:
        seen.append(event)

    bus.subscribe("unstable", PriceSeen, unstable)
    bus.subscribe("steady", PriceSeen, steady)
    event = price()
    with pytest.raises(ExceptionGroup, match=r"test\.price_seen"):
        await bus.publish(event)
    assert seen == [event]
    broken[0] = False
    await bus.publish(event)
    assert seen == [event, event]


def test_a_handler_name_is_used_once_for_each_event() -> None:
    async def handler(event: PriceSeen) -> None: ...

    bus = InMemoryBus()
    bus.subscribe("reader", PriceSeen, handler)
    with pytest.raises(ValueError, match="reader"):
        bus.subscribe("reader", PriceSeen, handler)
