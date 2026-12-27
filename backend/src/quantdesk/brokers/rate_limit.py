"""One limiter for all calls to one broker account. It always keeps room for cancels and exits."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from enum import StrEnum

from quantdesk.core.clock import Clock
from quantdesk.core.retry import CircuitBreaker, Operation, RateLimit


class Need(StrEnum):
    URGENT = "urgent"
    """Cancels, exits, and questions about an order whose state is unknown."""
    NORMAL = "normal"


class BrokerCalls:
    """The limit on calls, and a pause after five failures in a row.

    A cancel or an exit is tried even during that pause: waiting would be the greater danger.
    """

    def __init__(
        self,
        name: str,
        clock: Clock,
        *,
        calls: int,
        period: timedelta,
        kept_free: int,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not 0 < kept_free < calls:
            raise ValueError("some calls must be kept free, but not all")
        self._all = RateLimit(calls, period, clock, sleep)
        self._normal = RateLimit(calls - kept_free, period, clock, sleep)
        self._breaker = CircuitBreaker(name, clock)

    async def run[T](self, operation: Operation[T], need: Need = Need.NORMAL) -> T:
        if need is Need.URGENT:
            await self._all.wait()
            return await operation()

        async def in_turn() -> T:
            await self._normal.wait()
            await self._all.wait()
            return await operation()

        return await self._breaker.call(in_turn)
