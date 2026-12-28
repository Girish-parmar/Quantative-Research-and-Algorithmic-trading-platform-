from datetime import UTC, datetime, timedelta

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.retry import RateLimit


async def test_calls_never_pass_the_limit_in_any_window() -> None:
    clock = SimulatedClock(datetime(2025, 1, 2, tzinfo=UTC))
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock.advance(timedelta(seconds=seconds))

    limit = RateLimit(3, timedelta(seconds=60), clock, sleep)
    calls = []
    for _ in range(10):
        await limit.wait()
        calls.append(clock.now())
        clock.advance(timedelta(seconds=5))
    for index, start in enumerate(calls):
        assert sum(start <= call < start + timedelta(seconds=60) for call in calls[index:]) <= 3
    assert calls[-1] - calls[0] == timedelta(seconds=180)
    assert all(wait > 0 for wait in waits)
