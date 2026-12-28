"""Timeouts, retries and the circuit breaker.

Reads may be repeated. An order is sent once: if the answer is unclear it becomes ORDER_UNKNOWN, and
the caller must ask the broker about it.
"""

import asyncio
import random
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from quantdesk.core.clock import Clock
from quantdesk.core.errors import AppError, BrokerError, ErrorCode, OrderError

type Operation[T] = Callable[[], Awaitable[T]]

_WAITS = (1, 2, 4, 8)
_EXTRA_SHARE = 0.25
_CLEAR_ANSWERS = {ErrorCode.BROKER_REJECTED, ErrorCode.BROKER_RATE_LIMIT, ErrorCode.BROKER_LOGIN_NEEDED}


async def retry_read[T](
    operation: Operation[T], *, timeout: float, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> T:
    """Try a read up to 5 times. Never use this for an order."""
    for wait in _WAITS:
        try:
            async with asyncio.timeout(timeout):
                return await operation()
        except (AppError, OSError) as error:  # TimeoutError is an OSError
            if isinstance(error, AppError) and not error.retryable:
                raise
            asked = error.retry_after if isinstance(error, AppError) else None
        extra = wait * _EXTRA_SHARE * random.random()  # noqa: S311 - only spreads out the calls
        await sleep(wait + extra if asked is None else asked)
    async with asyncio.timeout(timeout):
        return await operation()


async def submit_once[T](operation: Operation[T], *, timeout: float) -> T:
    """Send an order one time. Only a clear answer from the broker is passed on as it is."""
    try:
        async with asyncio.timeout(timeout):
            return await operation()
    except Exception as error:
        if isinstance(error, AppError) and error.code in _CLEAR_ANSWERS:
            error.retryable = False
            raise
        raise OrderError(
            "The broker did not confirm the order.",
            action="Do not send it again. Look it up at the broker by its client order ID.",
            code=ErrorCode.ORDER_UNKNOWN,
        ) from error


class RateLimit:
    """Waits, so that no period of this length ever has more calls than allowed."""

    def __init__(
        self,
        calls: int,
        period: timedelta,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._last: deque[datetime] = deque(maxlen=calls)
        self._period = period
        self._clock = clock
        self._sleep = sleep
        self._turn = asyncio.Lock()

    async def wait(self) -> None:
        async with self._turn:
            while len(self._last) == self._last.maxlen:
                left = self._last[0] + self._period - self._clock.now()
                if left <= timedelta(0):
                    break
                await self._sleep(left.total_seconds())
            self._last.append(self._clock.now())


class CircuitBreaker:
    """After 5 failures in a row, stops calls for 30 seconds and then lets one through as a trial."""

    def __init__(
        self, name: str, clock: Clock, max_failures: int = 5, pause: timedelta = timedelta(seconds=30)
    ) -> None:
        self._name = name
        self._clock = clock
        self._max_failures = max_failures
        self._pause = pause
        self._failures = 0
        self._stopped_at: datetime | None = None
        self._trial_running = False

    async def call[T](self, operation: Operation[T]) -> T:
        self._refuse_if_stopped()
        self._trial_running = self._stopped_at is not None
        try:
            result = await operation()
        except (AppError, OSError) as error:
            self._record(failed=self._is_failure(error))
            raise
        finally:
            self._trial_running = False
        self._record(failed=False)
        return result

    def _refuse_if_stopped(self) -> None:
        if self._stopped_at is None:
            return
        wait = self._stopped_at + self._pause - self._clock.now()
        if wait > timedelta(0) or self._trial_running:
            raise BrokerError(
                f"{self._name} is not answering, so calls are paused.",
                action="Wait a moment. The connection is tried again automatically.",
                code=ErrorCode.BROKER_DOWN,
                retry_after=max(wait.total_seconds(), 1),
            )

    @staticmethod
    def _is_failure(error: AppError | OSError) -> bool:
        """A refusal is an answer: it proves that the other side is working."""
        if isinstance(error, AppError):
            return error.retryable or error.code == ErrorCode.ORDER_UNKNOWN
        return True

    def _record(self, *, failed: bool) -> None:
        self._failures = self._failures + 1 if failed else 0
        self._stopped_at = self._clock.now() if self._failures >= self._max_failures else None
