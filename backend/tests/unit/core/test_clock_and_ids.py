from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from quantdesk.core.clock import ClockError, SimulatedClock, SystemClock, ensure_utc
from quantdesk.core.ids import client_order_id, new_id, new_trace_id

START = datetime(2025, 1, 2, 14, 30, tzinfo=UTC)


def test_system_clock_is_utc_and_current() -> None:
    before = datetime.now(UTC)
    now = SystemClock().now()
    assert now.tzinfo is UTC
    assert before <= now <= datetime.now(UTC)


def test_simulated_clock_only_moves_forward() -> None:
    clock = SimulatedClock(START)
    clock.advance(timedelta(minutes=1))
    assert clock.now() == START + timedelta(minutes=1)
    clock.move_to(clock.now())
    with pytest.raises(ClockError):
        clock.move_to(START)


def test_times_without_a_zone_are_refused_and_others_become_utc() -> None:
    with pytest.raises(ClockError):
        ensure_utc(datetime(2025, 1, 2, 14, 30))  # noqa: DTZ001
    with pytest.raises(ClockError):
        SimulatedClock(datetime(2025, 1, 2, 14, 30))  # noqa: DTZ001
    india = datetime(2025, 1, 2, 20, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert ensure_utc(india) == START
    assert ensure_utc(india).tzinfo is UTC


def test_ids_are_unique_and_trace_ids_sort_by_time() -> None:
    assert len({new_id() for _ in range(1000)}) == 1000
    clock = SimulatedClock(START)
    first = new_trace_id(clock)
    clock.advance(timedelta(milliseconds=1))
    second = new_trace_id(clock)
    assert first < second
    assert len(first) == 26
    assert first.isalnum()


def test_client_order_id_is_the_same_for_the_same_intent() -> None:
    intent = UUID("12345678-1234-5678-1234-567812345678")
    assert client_order_id(intent) == client_order_id(intent) == "qd-12345678123456781234567812345678"
    assert client_order_id(new_id()) != client_order_id(new_id())
