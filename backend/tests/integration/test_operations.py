import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from integration_helpers import browser, sign_in
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock, SystemClock
from quantdesk.core.database import save_event
from quantdesk.core.events import ProcessStarted
from quantdesk.core.redis_bus import STREAM, RedisBus
from quantdesk.notifications.models import Alert
from quantdesk.operations.health import HealthChecks
from quantdesk.operations.models import PROCESSES
from quantdesk.operations.service import OperationsService

SECOND, MINUTE, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)


@pytest.fixture
async def owner(container: Container, redis: Redis) -> AsyncIterator[UUID]:
    """An owner who can receive alerts, and an empty Redis."""
    user_id = (await container.access.invite("olive", Role.OWNER)).user_id
    await sign_in(container, user_id)
    yield user_id


async def alerts(container: Container, owner: UUID) -> list[Alert]:
    return await container.notifications.inbox(owner)


# ---- stopped processes ----


async def beat_all_but(silent: str, service: OperationsService) -> None:
    for name in PROCESSES:
        if name != silent:
            await service.beat(name)


async def test_a_stopped_process_raises_one_alert_within_60_seconds(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    service = container.operations
    for _ in range(6):
        for name in PROCESSES:
            await service.beat(name)
        assert await service.watch() == []
        clock.advance(10 * SECOND)
    stopped_at = clock.now() - 10 * SECOND
    while not (found := await alerts(container, owner)):
        await beat_all_but("scheduler", service)
        await service.watch()
        clock.advance(10 * SECOND)
        assert clock.now() - stopped_at <= 60 * SECOND
    assert found[0].code == "PROCESS_STOPPED"
    assert found[0].severity == "critical"
    assert "scheduler" in found[0].title
    for _ in range(10):
        await beat_all_but("scheduler", service)
        await service.watch()
        clock.advance(10 * SECOND)
    assert len(await alerts(container, owner)) == 1


async def test_a_process_that_comes_back_and_stops_again_raises_a_new_alert(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    service = container.operations
    for expected in (1, 2):
        for name in PROCESSES:
            await service.beat(name)
        await service.watch()
        clock.advance(40 * SECOND)
        await beat_all_but("scheduler", service)
        assert await service.watch() == ["scheduler"]
        assert await service.watch() == []
        assert len(await alerts(container, owner)) == expected


async def test_a_restart_gives_the_others_time_to_start(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    """After a night switched off, old heartbeats are no reason for an alarm. Never starting is."""
    await container.operations.beat("scheduler")
    clock.advance(8 * HOUR)
    container.operations.watching_since = clock.now()
    await container.operations.beat("api")
    assert await container.operations.watch() == []
    clock.advance(40 * SECOND)
    await beat_all_but("scheduler", container.operations)
    assert await container.operations.watch() == ["scheduler"]


async def test_a_stopped_database_is_reported_without_the_database(
    container: Container, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def record(notice: object) -> None:
        sent.append(getattr(notice, "code", ""))

    def broken() -> None:
        raise OperationalError("select 1", {}, Exception("down"))

    monkeypatch.setattr(container.notifications, "send_directly", record)
    monkeypatch.setattr(container.database, "transaction", broken)
    started = clock.now()
    while not sent:
        await container.operations.watch()
        clock.advance(10 * SECOND)
        assert clock.now() - started <= 60 * SECOND
    await container.operations.watch()
    assert sent == ["PROCESS_STOPPED"]
    clock.advance(16 * MINUTE)
    await container.operations.watch()
    assert len(sent) == 2


# ---- error log ----


def fail(container: Container, message: str = "job.failed") -> None:
    logger = logging.Logger("quantdesk.example")
    logger.addHandler(container.operations.collector)
    logger.error(message)


async def test_repeated_errors_are_one_group_and_one_alert(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    for _ in range(20):
        for _ in range(5):
            fail(container)
        await container.operations.save_errors()
        clock.advance(MINUTE)
    (group,) = await container.operations.errors()
    assert group.count == 100
    assert group.last_seen - group.first_seen == 19 * MINUTE
    assert len(await alerts(container, owner)) == 1


async def test_an_error_that_returns_later_raises_a_new_alert(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    for wait in (0 * HOUR, 2 * HOUR):
        clock.advance(wait)
        fail(container)
        await container.operations.save_errors()
    assert len(await container.operations.errors()) == 1
    assert len(await alerts(container, owner)) == 2


async def test_an_error_that_never_stops_is_repeated_once_a_day(
    container: Container, owner: UUID, clock: SimulatedClock
) -> None:
    for _ in range(50):
        fail(container)
        await container.operations.save_errors()
        clock.advance(30 * MINUTE)
    assert len(await alerts(container, owner)) == 2


async def test_errors_wait_in_memory_while_the_database_is_down(
    container: Container, owner: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise OperationalError("select 1", {}, Exception("down"))

    fail(container)
    with monkeypatch.context() as patch:
        patch.setattr(container.database, "transaction", broken)
        with pytest.raises(OperationalError):
            await container.operations.save_errors()
    fail(container)
    await container.operations.save_errors()
    assert (await container.operations.errors())[0].count == 2


# ---- health ----


def checks(
    container: Container,
    disk_free: Callable[[Path], float] = lambda _: 0.5,
    memory_free: Callable[[], float] = lambda: 0.5,
) -> HealthChecks:
    return HealthChecks(
        container.database,
        container.redis,
        RedisBus(container.redis),
        SystemClock(),
        container.settings.operations,
        disk_free=disk_free,
        memory_free=memory_free,
    )


async def test_healthy_stores_pass(container: Container, owner: UUID) -> None:
    items = {item.name: item for item in await checks(container).run()}
    assert set(items) == {"disk", "memory", "database", "clock", "redis", "events", "backup"}
    assert [name for name, item in items.items() if not item.ok] == ["backup"]  # there is none yet


async def test_each_problem_is_noticed(
    container: Container, owner: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def problems(health: HealthChecks) -> dict[str, str]:
        return {
            item.name: str(item.code) for item in await health.run() if not item.ok and item.name != "backup"
        }

    assert await problems(checks(container, disk_free=lambda _: 0.001)) == {"disk": "DISK_LOW"}
    assert await problems(checks(container, memory_free=lambda: 0.01)) == {"memory": "SYSTEM_UNAVAILABLE"}
    drifted = checks(container)
    drifted.clock = container.clock  # this one shows 2025
    assert (await problems(drifted))["clock"] == "CLOCK_DRIFT"

    async def refuse(*_: object, **__: object) -> None:
        raise ConnectionError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(container.redis, "ping", refuse)
        assert (await problems(checks(container)))["redis"] == "PROCESS_STOPPED"


class TimeServer(asyncio.DatagramProtocol):
    """Answers as RFC 4330 says, with a clock that is wrong by `off` seconds."""

    def __init__(self, off: float, change: Callable[[bytearray], object] = lambda _: None) -> None:
        self.off, self.change = off, change
        self.lose = self.asked = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, address: tuple[str | Any, int]) -> None:
        self.asked += 1
        if self.asked <= self.lose:
            return
        now = int((time.time() + self.off + 2_208_988_800) * 2**32)
        reply = bytearray(48)
        reply[0], reply[1] = 0x24, 2
        reply[24:32] = data[40:48]
        reply[32:40] = reply[40:48] = now.to_bytes(8)
        self.change(reply)
        self.transport.sendto(bytes(reply), address)


@pytest.mark.parametrize(
    ("off", "change", "code"),
    [
        (0.0, lambda _: None, None),
        (5.0, lambda _: None, "CLOCK_DRIFT"),
        (-5.0, lambda _: None, "CLOCK_DRIFT"),
        (0.0, lambda reply: reply.__setitem__(1, 0), "SYSTEM_UNAVAILABLE"),  # "do not ask me"
        (0.0, lambda reply: reply.__setitem__(30, reply[30] ^ 1), "SYSTEM_UNAVAILABLE"),  # not our question
        (0.0, lambda reply: reply.__setitem__(0, 0xE4), "SYSTEM_UNAVAILABLE"),  # it is lost itself
    ],
)  # fmt: skip
async def test_the_clock_is_compared_with_one_outside(
    container: Container, owner: UUID, off: float, change: Callable[[bytearray], object], code: str | None
) -> None:
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: TimeServer(off, change), local_addr=("127.0.0.1", 0)
    )
    place = "{}:{}".format(*transport.get_extra_info("sockname"))
    settings = container.settings.operations.model_copy(update={"time_server": place})
    health = HealthChecks(
        container.database, container.redis, RedisBus(container.redis), SystemClock(), settings
    )
    (item,) = [item for item in await health.run() if item.name == "clock"]
    transport.close()
    assert (item.code, "outside" in item.detail) == (code, code != "SYSTEM_UNAVAILABLE"), item


async def test_one_lost_question_about_the_time_is_no_alarm(container: Container, owner: UUID) -> None:
    server = TimeServer(0.0)
    server.lose = 1
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: server, local_addr=("127.0.0.1", 0)
    )
    place = "{}:{}".format(*transport.get_extra_info("sockname"))
    settings = container.settings.operations.model_copy(update={"time_server": place})
    health = HealthChecks(
        container.database, container.redis, RedisBus(container.redis), SystemClock(), settings
    )
    for _ in range(3):  # the server is asked once, not at every look
        assert "clock" not in [item.name for item in await health.run() if not item.ok]
    transport.close()
    assert server.asked == 2


async def test_a_waiting_event_is_noticed(container: Container, owner: UUID) -> None:
    old = SimulatedClock(SystemClock().now() - 10 * MINUTE)
    event = ProcessStarted.create(old, "t", process="api", code_version="1")
    async with container.database.transaction() as session:
        await save_event(session, event)
    items = {item.name: item for item in await checks(container).run()}
    assert not items["events"].ok


async def test_health_problems_reach_the_error_log(container: Container, owner: UUID) -> None:
    container.operations.health = checks(container, disk_free=lambda _: 0.001)
    for _ in range(3):
        await container.operations.check_health()
    groups = {group.code: group.count for group in await container.operations.errors()}
    assert groups["DISK_LOW"] == 3
    assert [a.code for a in await alerts(container, owner)].count("DISK_LOW") == 1


# ---- cleaning up ----


async def test_old_events_are_removed_but_never_an_unfinished_one(container: Container, owner: UUID) -> None:
    real = SystemClock()
    bus, seen = RedisBus(container.redis), []

    async def handle(event: ProcessStarted) -> None:
        seen.append(event.event_id)

    bus.subscribe("reader", ProcessStarted, handle)
    for _ in range(3):
        await bus.publish(ProcessStarted.create(real, "t", process="api", code_version="1"))
    soon = real.now() + MINUTE
    assert await bus.poll(limit=1) == 1
    await bus.trim(soon)
    assert await container.redis.xlen(STREAM) == 2
    assert await bus.oldest_waiting() is not None
    await bus.poll()
    assert await bus.oldest_waiting() is None
    await bus.trim(soon)
    assert await container.redis.xlen(STREAM) == 0
    assert len(seen) == 3


async def test_old_published_rows_are_removed(
    container: Container, clock: SimulatedClock, owner: UUID
) -> None:
    async with container.database.transaction() as session:
        for _ in range(2):
            await save_event(session, ProcessStarted.create(clock, "t", process="api", code_version="1"))
        await session.execute(
            text("update outbox set published_at = :now where id = 1"), {"now": clock.now()}
        )
    clock.advance(timedelta(days=6))
    await container.operations.clean_up()
    assert await count(container, "outbox") == 2
    clock.advance(timedelta(days=2))
    await container.operations.clean_up()
    assert await count(container, "outbox") == 1


async def count(container: Container, table: str) -> int:
    async with container.database.transaction() as session:
        return int(await session.scalar(text(f"select count(*) from {table}")) or 0)  # noqa: S608


# ---- daily jobs ----


async def test_a_daily_job_runs_once_a_day_even_after_a_restart(
    container: Container, clock: SimulatedClock
) -> None:
    runs: list[int] = []

    async def work() -> None:
        runs.append(1)

    async def again(action: Callable[[], Awaitable[None]] = work) -> int:
        await container.operations.run_daily("backup", action)
        return len(runs)

    assert await again() == 1
    assert await again() == 1
    clock.advance(23 * HOUR)
    assert await again() == 1
    clock.advance(HOUR)
    assert await again() == 2

    async def broken() -> None:
        raise ValueError("no space")

    clock.advance(24 * HOUR)
    with pytest.raises(ValueError, match="no space"):
        await again(broken)
    assert await again() == 2
    clock.advance(HOUR)  # a failure is tried again after an hour
    assert await again() == 3
    await container.operations.request_backup()
    assert await again() == 4


# ---- routes ----


async def test_the_owner_sees_health_errors_and_backups(container: Container, owner: UUID) -> None:
    await container.operations.beat("api")
    fail(container)
    await container.operations.save_errors()
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, owner))
        health = (await client.get("/api/v1/operations/health")).json()
        running = {p["name"]: p["running"] for p in health["processes"]}
        assert running == {
            "api": True,
            "scheduler": False,
            "marketdata": False,
            "trader": False,
            "watchdog": False,
            "research": False,
        }
        assert health["versions"]["postgresql"].startswith("17")
        assert health["ok"] is False
        assert (await client.get("/api/v1/operations/errors")).json()[0]["count"] == 1
        assert (await client.get("/api/v1/operations/backups")).json() == []
        assert (await client.post("/api/v1/operations/backups")).json() == {"status": "requested"}
