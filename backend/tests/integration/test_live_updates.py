"""The one live connection of each open page, over a real port."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import uvicorn
from fastapi import FastAPI
from httpx import AsyncClient
from integration_helpers import ORIGIN, browser, sign_in
from sqlalchemy import text
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from quantdesk.access.api import SESSION_COOKIE
from quantdesk.access.models import Role
from quantdesk.apps import api
from quantdesk.apps.api import LiveUpdates, create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.database import Database, metadata
from quantdesk.core.errors import SystemProblem

SCHEMA = Path(__file__).resolve().parents[3] / "frontend/src/api/generated/openapi.json"
SILENT = {
    "alembic_version", "sessions", "stored_secrets", "audit_events", "outbox", "processed_events",
    "process_heartbeats", "open_interest", "option_quotes", "live_bars", "slippage_fills", "broker_symbols",
    "trade_excursions", "holdout_locks", "feature_sets", "ledger_entries", "setting_changes",
}  # fmt: skip
"""Nothing is announced for these: they are private, change all the time, or change with another table."""


@pytest.fixture
def app(container: Container, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(api, "BEAT", 0.2)
    return create_app(container)


@pytest.fixture
async def address(app: FastAPI) -> AsyncIterator[str]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None))
    work = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"127.0.0.1:{port}"
    server.should_exit = True
    await work


@pytest.fixture
async def viewer(container: Container) -> tuple[UUID, str]:
    person = (await container.access.invite("Viewer", Role.VIEWER)).user_id
    return person, await sign_in(container, person)


@asynccontextmanager
async def page(
    address: str, token: str | None, origin: str | None = ORIGIN
) -> AsyncIterator[ClientConnection]:
    headers = {"Cookie": f"{SESSION_COOKIE}={token}"} if token else {}
    path = f"ws://{address}/api/v1/updates"
    async with connect(path, origin=origin, additional_headers=headers, proxy=None) as socket:  # type: ignore[arg-type]
        yield socket


async def message(socket: ClientConnection) -> dict[str, Any]:
    async with asyncio.timeout(5):
        found: dict[str, Any] = json.loads(await socket.recv())
        return found


async def until(socket: ClientConnection, right: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    while True:
        found = await message(socket)
        if right(found):
            return found


async def test_a_page_hears_what_changed_and_no_number_is_missing(
    container: Container, address: str, viewer: tuple[UUID, str]
) -> None:
    async with page(address, viewer[1]) as one, page(address, viewer[1]) as two:
        first, other = await message(one), await message(two)
        assert first["topics"] == []
        await container.users.rename(viewer[0], "New name")
        numbers = [first["number"]]
        while True:
            found = await message(one)
            numbers.append(found["number"])
            if found["topics"]:
                break
        assert found["topics"] == ["people"]
        assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))
        assert (await until(two, lambda item: bool(item["topics"])))["number"] == found["number"]
        assert other["number"] <= found["number"]


async def test_only_what_was_really_saved_is_announced(
    container: Container, address: str, viewer: tuple[UUID, str]
) -> None:
    async with page(address, viewer[1]) as socket:
        await message(socket)
        async with container.database.transaction() as session:
            await session.execute(text("update user_profiles set display_name = 'x' where false"))
        with pytest.raises(RuntimeError):
            async with container.database.transaction() as session:
                await session.execute(text("select pg_notify('changes', 'orders')"))
                raise RuntimeError
        for _ in range(4):
            assert (await message(socket))["topics"] == []


async def test_strangers_and_other_websites_are_refused(
    container: Container, address: str, viewer: tuple[UUID, str]
) -> None:
    cases = [(None, ORIGIN), ("wrong", ORIGIN), (viewer[1], "https://evil.example"), (viewer[1], None)]
    for token, origin in cases:
        with pytest.raises(InvalidStatus) as refused:
            async with page(address, token, origin):
                pass
        assert refused.value.response.status_code == 403


async def test_a_page_that_is_closed_is_not_an_error(
    address: str, viewer: tuple[UUID, str], caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        async with page(address, viewer[1]) as socket:
            await message(socket)
            socket.transport.abort()
    async with page(address, viewer[1]) as socket:
        for _ in range(4):
            await message(socket)
    assert not [item.getMessage() for item in caplog.records if item.levelname == "ERROR"]


async def test_noise_from_a_page_changes_nothing(
    container: Container, address: str, viewer: tuple[UUID, str], caplog: pytest.LogCaptureFixture
) -> None:
    """The server only talks here. What it hears is thrown away."""
    async with page(address, viewer[1]) as noisy, page(address, viewer[1]) as quiet:
        for text_or_bytes in ("{" * 900, "\x00", "'; DROP TABLE users; --", b"\xff" * 900, "") * 100:
            await noisy.send(text_or_bytes)
        await container.users.rename(viewer[0], "New name")
        for socket in (noisy, quiet):
            assert (await until(socket, lambda item: bool(item["topics"])))["topics"] == ["people"]
    assert not [item.getMessage() for item in caplog.records if item.levelname == "ERROR"]


async def closed_with(socket: ClientConnection) -> int:
    with pytest.raises(ConnectionClosed) as ended:
        async with asyncio.timeout(5):
            await until(socket, lambda _: False)
    assert ended.value.rcvd is not None
    return ended.value.rcvd.code


async def test_the_connection_ends_with_the_login(
    container: Container, app: FastAPI, address: str, viewer: tuple[UUID, str]
) -> None:
    async with page(address, viewer[1]) as socket, browser(app) as client:
        await message(socket)
        client.cookies.set(SESSION_COOKIE, viewer[1])
        assert (await client.post("/api/v1/auth/logout")).status_code == 200
        assert await closed_with(socket) == 4401


async def me(client: AsyncClient, *, background: bool) -> int:
    headers = {"X-Background": "1"} if background else {}
    return (await client.get("/api/v1/auth/me", headers=headers)).status_code


async def test_a_page_that_nobody_uses_does_not_keep_the_login_alive(
    container: Container, app: FastAPI, address: str, viewer: tuple[UUID, str], clock: SimulatedClock
) -> None:
    async with page(address, viewer[1]) as socket, browser(app) as client:
        client.cookies.set(SESSION_COOKIE, viewer[1])
        await message(socket)
        clock.advance(timedelta(minutes=20))
        assert await me(client, background=False) == 200  # someone is there: 30 new minutes
        clock.advance(timedelta(minutes=20))
        assert await me(client, background=True) == 200
        for _ in range(2):
            await message(socket)  # the open page asks for its login too, and that is no use either
        clock.advance(timedelta(minutes=11))
        assert await me(client, background=True) == 401
        assert await closed_with(socket) == 4401


async def test_every_table_is_announced_or_silent_on_purpose(database: Database) -> None:
    query = (
        "select c.relname from pg_trigger t join pg_class c on c.oid = t.tgrelid where t.tgname = 'announce'"
    )
    async with database.transaction() as session:
        announced = set((await session.scalars(text(query))).all())
    assert announced & SILENT == set()
    assert announced | SILENT == {table.name for table in metadata.sorted_tables} | {"alembic_version"}


class Broken:
    """A database whose connection is lost after the first words."""

    async def changes(self, _: float) -> AsyncIterator[frozenset[str]]:
        yield frozenset()
        await asyncio.sleep(0.05)
        yield frozenset({"orders"})
        raise OSError("gone")


async def test_a_lost_database_closes_every_page_instead_of_staying_silent() -> None:
    live = LiveUpdates(Broken())  # type: ignore[arg-type]
    with pytest.raises(SystemProblem), live.open():
        pass  # nobody listens yet, so nothing may look connected
    work = asyncio.create_task(live.run())
    await asyncio.sleep(0.02)
    with live.open() as messages:
        async with asyncio.timeout(5):
            found = [json.loads(item)["topics"] async for item in messages]
    assert found == [[], ["orders"]]
    with pytest.raises(OSError, match="gone"):
        await work
    with pytest.raises(SystemProblem), live.open():
        pass


async def test_a_page_that_is_too_slow_misses_a_number_and_can_see_it() -> None:
    class Busy:
        async def changes(self, _: float) -> AsyncIterator[frozenset[str]]:
            yield frozenset()
            await asyncio.sleep(0.05)
            for _ in range(500):
                yield frozenset({"orders"})
            await asyncio.sleep(0.05)
            yield frozenset({"risk"})
            await asyncio.sleep(60)

    live = LiveUpdates(Busy())  # type: ignore[arg-type]
    work = asyncio.create_task(live.run())
    await asyncio.sleep(0.02)
    with live.open() as messages:
        await asyncio.sleep(0.05)
        numbers = []
        async for item in messages:
            numbers.append(json.loads(item)["number"])
            if json.loads(item)["topics"] == ["risk"]:
                break
    assert len(numbers) < 200
    assert numbers[-1] - numbers[-2] > 1
    work.cancel()


async def test_the_description_for_the_browser_is_up_to_date(app: FastAPI) -> None:
    """If this fails, run `npm run generate` in frontend/."""
    assert json.loads(SCHEMA.read_text()) == json.loads(json.dumps(app.openapi()))
