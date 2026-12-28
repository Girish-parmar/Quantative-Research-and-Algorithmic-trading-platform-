"""Checks of disk, memory, database, clock, Redis, waiting events and backups."""

import asyncio
import platform
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import psutil
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

import quantdesk
from quantdesk.core.clock import Clock
from quantdesk.core.config import OperationsSettings
from quantdesk.core.database import Database, oldest_unpublished
from quantdesk.core.errors import ErrorCode
from quantdesk.core.redis_bus import RedisBus
from quantdesk.operations.models import HealthItem
from quantdesk.operations.repository import OperationsRepository

_NEW_YORK = ZoneInfo("America/New_York")
_SECONDS = 5
_QUESTIONS, _WAIT_FOR_TIME, _ASK_FOR_TIME_EVERY = 3, 1.0, 60.0
# My choice, all four.
_MIN_FREE_MEMORY = 0.05
_MAX_CLOCK_DIFFERENCE = timedelta(seconds=2)
_MAX_EVENT_WAIT = timedelta(minutes=5)
_MAX_BACKUP_AGE = timedelta(hours=36)


def disk_free(path: Path) -> float:
    """The free share of the disk that holds this folder, or its nearest existing parent."""
    path = path.absolute()
    while not path.exists():
        path = path.parent
    usage = psutil.disk_usage(str(path))
    return float(usage.free / usage.total)


def memory_free() -> float:
    memory = psutil.virtual_memory()
    return float(memory.available / memory.total)


class _Answer(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.data: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, _: object) -> None:
        if not self.data.done():
            self.data.set_result(data)

    def error_received(self, error: Exception) -> None:
        if not self.data.done():
            self.data.set_exception(error)


async def _ask_again_if_lost(server: str, clock: Clock) -> timedelta:
    """The question may get lost on its way, which says nothing about the clock."""
    for _ in range(_QUESTIONS - 1):
        try:
            async with asyncio.timeout(_WAIT_FOR_TIME):
                return await _ahead_of_outside(server, clock)
        except TimeoutError:
            continue
    return await _ahead_of_outside(server, clock)


async def _ahead_of_outside(server: str, clock: Clock) -> timedelta:
    """Asks a time server one question (RFC 4330). It learns nothing but that somebody asks."""
    host, _, port = server.partition(":")
    transport, answer = await asyncio.get_running_loop().create_datagram_endpoint(
        _Answer, remote_addr=(host, int(port or 123))
    )
    try:
        question = secrets.token_bytes(8)
        sent = clock.now()
        transport.sendto(b"\x23" + bytes(39) + question)
        data = await answer.data
        heard = clock.now()
    finally:
        transport.close()
    knows_the_time = len(data) >= 48 and data[0] >> 6 != 3 and data[0] & 7 == 4 and 1 <= data[1] <= 15
    if not knows_the_time or data[24:32] != question:
        raise OSError("not an answer of a time server")
    arrived, left = _moment(data[32:40]), _moment(data[40:48])
    return ((sent - arrived) + (heard - left)) / 2


def _moment(data: bytes) -> datetime:
    """Seconds since 1900, or since 2036 when the first bit is not set."""
    begin = (
        datetime(1900, 1, 1, tzinfo=UTC) if data[0] & 0x80 else datetime(2036, 2, 7, 6, 28, 16, tzinfo=UTC)
    )
    return begin + timedelta(seconds=int.from_bytes(data) / 2**32)


class HealthChecks:
    def __init__(
        self,
        database: Database,
        redis: Redis,
        bus: RedisBus,
        clock: Clock,
        settings: OperationsSettings,
        *,
        disk_free: Callable[[Path], float] = disk_free,
        memory_free: Callable[[], float] = memory_free,
    ) -> None:
        self._database = database
        self._redis = redis
        self._bus = bus
        self.clock = clock
        self._settings = settings
        self._disk_free = disk_free
        self._memory_free = memory_free
        self._outside: tuple[float, timedelta] | None = None

    async def run(self) -> list[HealthItem]:
        """Every check runs, whatever happens to the others. No answer counts as a problem."""
        stopped = ErrorCode.PROCESS_STOPPED
        return list(
            await asyncio.gather(
                self._guard("disk", self._disk, ErrorCode.SYSTEM_UNAVAILABLE),
                self._guard("memory", self._memory, ErrorCode.SYSTEM_UNAVAILABLE),
                self._guard("database", self._store, stopped),
                self._guard("clock", self._clock_difference, ErrorCode.SYSTEM_UNAVAILABLE),
                self._guard("redis", self._ping, stopped),
                self._guard("events", self._events, ErrorCode.SYSTEM_UNAVAILABLE),
                self._guard("backup", self._backup, ErrorCode.SYSTEM_UNAVAILABLE),
            )
        )

    @staticmethod
    async def _guard(name: str, check: Callable[[], Awaitable[HealthItem]], code: ErrorCode) -> HealthItem:
        try:
            async with asyncio.timeout(_SECONDS):
                return await check()
        except (SQLAlchemyError, RedisError, OSError) as error:  # includes a timeout
            return HealthItem(name, f"The check failed: {type(error).__name__}.", code)

    async def _disk(self) -> HealthItem:
        free = self._disk_free(self._settings.backup_directory)
        low = free < self._settings.min_free_disk
        return HealthItem("disk", f"{free:.0%} of the disk is free.", ErrorCode.DISK_LOW if low else None)

    async def _memory(self) -> HealthItem:
        free = self._memory_free()
        low = free < _MIN_FREE_MEMORY
        return HealthItem("memory", f"{free:.0%} free.", ErrorCode.SYSTEM_UNAVAILABLE if low else None)

    async def _store(self) -> HealthItem:
        await self._database.check()
        return HealthItem("database", "Answers.")

    async def _clock_difference(self) -> HealthItem:
        """The database often shares our clock. Then only a time server outside finds a mistake."""
        if self._settings.time_server:
            now = time.monotonic()
            if self._outside is None or now - self._outside[0] > _ASK_FOR_TIME_EVERY:
                self._outside = now, abs(await _ask_again_if_lost(self._settings.time_server, self.clock))
            away = self._outside[1]
            code = ErrorCode.CLOCK_DRIFT if away > _MAX_CLOCK_DIFFERENCE else None
            return HealthItem(
                "clock", f"{away.total_seconds():.1f} seconds from the time server outside.", code
            )
        before = self.clock.now()
        async with self._database.transaction() as session:
            theirs = cast(datetime, await session.scalar(select(func.clock_timestamp())))
        after = self.clock.now()
        away = max(before - theirs, theirs - after, timedelta(0))
        code = ErrorCode.CLOCK_DRIFT if away > _MAX_CLOCK_DIFFERENCE else None
        return HealthItem("clock", f"{away.total_seconds():.1f} seconds from the database clock.", code)

    async def _ping(self) -> HealthItem:
        await cast(Awaitable[Any], self._redis.ping())
        return HealthItem("redis", "Answers.")

    async def _events(self) -> HealthItem:
        """An event that keeps failing stays in line, so its age shows the problem."""
        async with self._database.transaction() as session:
            waiting = [await oldest_unpublished(session), await self._bus.oldest_waiting()]
        oldest = min((moment for moment in waiting if moment is not None), default=None)
        if oldest is None or self.clock.now() - oldest <= _MAX_EVENT_WAIT:
            return HealthItem("events", "No event waits too long.")
        text = f"An event has been waiting since {oldest.astimezone(_NEW_YORK):%Y-%m-%d %H:%M} in New York."
        return HealthItem("events", text, ErrorCode.SYSTEM_UNAVAILABLE)

    async def _backup(self) -> HealthItem:
        async with self._database.transaction() as session:
            newest = await OperationsRepository(session).backups(limit=1)
        if newest and self.clock.now() - newest[0].created_at <= _MAX_BACKUP_AGE:
            return HealthItem(
                "backup", f"Made at {newest[0].created_at.astimezone(_NEW_YORK):%Y-%m-%d %H:%M} in New York."
            )
        return HealthItem("backup", "There is no recent backup.", ErrorCode.SYSTEM_UNAVAILABLE)

    async def versions(self) -> dict[str, str]:
        async with self._database.transaction() as session:
            postgresql = str(await session.scalar(text("show server_version")))
        info = await self._redis.info("server")
        return {
            "quantdesk": quantdesk.__version__,
            "python": platform.python_version(),
            "postgresql": postgresql,
            "redis": str(info["redis_version"]),
        }
