import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.errors import AppError, BrokerError, ErrorCode, InputError, OrderError
from quantdesk.core.retry import CircuitBreaker, retry_read, submit_once


class Call:
    """Fails with the given errors in turn, then answers."""

    def __init__(self, *failures: Exception) -> None:
        self.failures = list(failures)
        self.count = 0

    async def __call__(self) -> str:
        self.count += 1
        if self.failures:
            raise self.failures.pop(0)
        return "answer"


class Hang(Call):
    async def __call__(self) -> str:
        self.count += 1
        await asyncio.sleep(60)
        return "too late"


class Sleeper:
    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def down() -> BrokerError:
    return BrokerError("down", code=ErrorCode.BROKER_DOWN)


# ---- reads ----------------------------------------------------------


async def test_a_read_waits_1_2_4_8_seconds_with_a_small_addition_and_stops_after_5_tries() -> None:
    call, sleep = Call(*[down() for _ in range(9)]), Sleeper()
    with pytest.raises(BrokerError):
        await retry_read(call, timeout=1, sleep=sleep)
    assert call.count == 5
    for wait, base in zip(sleep.waits, (1, 2, 4, 8), strict=True):
        assert base <= wait <= base * 1.25


@pytest.mark.parametrize("failure", [down(), TimeoutError(), ConnectionResetError()])
async def test_a_read_recovers(failure: Exception) -> None:
    call = Call(failure)
    assert await retry_read(call, timeout=1, sleep=Sleeper()) == "answer"
    assert call.count == 2


async def test_a_slow_read_is_cut_off() -> None:
    call = Hang()
    with pytest.raises(TimeoutError):
        await retry_read(call, timeout=0.001, sleep=Sleeper())
    assert call.count == 5


async def test_a_rate_limit_waits_as_long_as_the_broker_asks() -> None:
    sleep = Sleeper()
    await retry_read(
        Call(BrokerError("slow down", code=ErrorCode.BROKER_RATE_LIMIT, retry_after=42)),
        timeout=1,
        sleep=sleep,
    )
    assert sleep.waits == [42]


@pytest.mark.parametrize(
    "failure", [InputError("x"), BrokerError("x", code=ErrorCode.BROKER_REJECTED), ValueError("a bug")]
)
async def test_a_refusal_or_a_bug_is_not_tried_again(failure: Exception) -> None:
    call = Call(failure)
    with pytest.raises(type(failure)):
        await retry_read(call, timeout=1, sleep=Sleeper())
    assert call.count == 1


# ---- orders ---------------------------------------------------------


async def test_a_timed_out_order_is_unknown_and_never_sent_again() -> None:
    call = Hang()
    with pytest.raises(OrderError) as caught:
        await submit_once(call, timeout=0.001)
    assert caught.value.code == ErrorCode.ORDER_UNKNOWN
    assert call.count == 1


async def test_even_inside_a_read_retry_an_order_is_sent_once() -> None:
    call = Hang()
    with pytest.raises(OrderError):
        await retry_read(lambda: submit_once(call, timeout=0.001), timeout=1, sleep=Sleeper())
    assert call.count == 1


@pytest.mark.parametrize("failure", [ConnectionResetError(), down(), RuntimeError("library bug")])
async def test_any_unclear_failure_makes_an_order_unknown(failure: Exception) -> None:
    call = Call(failure)
    with pytest.raises(OrderError) as caught:
        await submit_once(call, timeout=1)
    assert caught.value.code == ErrorCode.ORDER_UNKNOWN
    assert caught.value.__cause__ is failure
    assert call.count == 1


@pytest.mark.parametrize(
    "code", [ErrorCode.BROKER_REJECTED, ErrorCode.BROKER_RATE_LIMIT, ErrorCode.BROKER_LOGIN_NEEDED]
)
async def test_a_clear_no_from_the_broker_stays_a_clear_no(code: ErrorCode) -> None:
    call = Call(BrokerError("no", code=code))
    with pytest.raises(BrokerError):
        await retry_read(lambda: submit_once(call, timeout=1), timeout=1, sleep=Sleeper())
    assert call.count == 1


# ---- circuit breaker ------------------------------------------------


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(datetime(2025, 1, 2, tzinfo=UTC))


async def fail(breaker: CircuitBreaker, times: int, failure: Exception | None = None) -> None:
    for _ in range(times):
        with pytest.raises((AppError, OSError)):
            await breaker.call(Call(failure or down()))


async def refused(breaker: CircuitBreaker) -> bool:
    call = Call()
    try:
        await breaker.call(call)
    except BrokerError as error:
        assert error.code == ErrorCode.BROKER_DOWN
        assert call.count == 0
        return True
    return False


async def test_five_failures_in_a_row_stop_calls_for_30_seconds(clock: SimulatedClock) -> None:
    breaker = CircuitBreaker("alpaca", clock)
    await fail(breaker, 4)
    assert not await refused(breaker)  # a success starts the count again
    await fail(breaker, 5)
    assert await refused(breaker)
    clock.advance(timedelta(seconds=29))
    assert await refused(breaker)
    clock.advance(timedelta(seconds=1))
    assert not await refused(breaker)
    assert not await refused(breaker)


async def test_a_failed_trial_stops_calls_again(clock: SimulatedClock) -> None:
    breaker = CircuitBreaker("alpaca", clock)
    await fail(breaker, 5, ConnectionResetError())
    clock.advance(timedelta(seconds=30))
    await fail(breaker, 1)
    assert await refused(breaker)


async def test_only_one_trial_runs_at_a_time(clock: SimulatedClock) -> None:
    breaker = CircuitBreaker("alpaca", clock)
    await fail(breaker, 5)
    clock.advance(timedelta(seconds=30))
    release = asyncio.Event()

    async def slow() -> str:
        await release.wait()
        return "answer"

    trial = asyncio.create_task(breaker.call(slow))
    await asyncio.sleep(0)
    assert await refused(breaker)
    release.set()
    assert await trial == "answer"
    assert not await refused(breaker)


async def test_a_cancelled_trial_does_not_block_the_next_one(clock: SimulatedClock) -> None:
    breaker = CircuitBreaker("alpaca", clock)
    await fail(breaker, 5)
    clock.advance(timedelta(seconds=30))
    trial = asyncio.create_task(breaker.call(Hang()))
    await asyncio.sleep(0)
    trial.cancel()
    with pytest.raises(asyncio.CancelledError):
        await trial
    assert not await refused(breaker)


async def test_rejections_do_not_count_but_unknown_orders_do(clock: SimulatedClock) -> None:
    breaker = CircuitBreaker("alpaca", clock)
    await fail(breaker, 9, BrokerError("no", code=ErrorCode.BROKER_REJECTED))
    assert not await refused(breaker)
    await fail(breaker, 5, OrderError("?", code=ErrorCode.ORDER_UNKNOWN))
    assert await refused(breaker)
