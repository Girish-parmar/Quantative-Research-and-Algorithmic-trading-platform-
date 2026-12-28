import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient, Response
from integration_helpers import LIMIT, ORIGIN
from pydantic import BaseModel

from quantdesk.apps.api import create_app, server_options
from quantdesk.apps.middleware import caller_of
from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Permission, requires
from quantdesk.core.errors import BrokerError, ErrorCode, RiskError
from quantdesk.core.logging import configure_logging
from quantdesk.operations.models import PROCESSES, HealthItem

SECRET = "planted-secret"  # noqa: S105
HEALTH = "/api/v1/health"


class Order(BaseModel):
    quantity: int


@pytest.fixture
def app(container: Container) -> FastAPI:
    app = create_app(container)

    @app.get("/test/bug")
    @requires(Permission.PUBLIC)
    async def bug() -> None:
        raise RuntimeError(SECRET)

    @app.get("/test/risk")
    @requires(Permission.PUBLIC)
    async def risk() -> None:
        raise RiskError("This order would pass your daily loss limit.", action="Reduce the size.")

    @app.get("/test/broker")
    @requires(Permission.PUBLIC)
    async def broker() -> None:
        raise BrokerError("The broker is busy.", code=ErrorCode.BROKER_RATE_LIMIT, retry_after=7)

    @app.post("/test/order")
    @requires(Permission.PUBLIC)
    async def order(order: Order) -> int:
        return order.quantity

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        yield client


@pytest.fixture
def output(client: AsyncClient) -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    configure_logging("INFO", code_version="1", mode="paper", stream=stream)
    yield stream
    root.handlers[:] = handlers
    root.setLevel(level)


def error(response: Response, status: int, code: str) -> dict[str, Any]:
    """Every failed request has exactly this shape."""
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert set(body) == {"code", "message", "action", "trace_id", "retryable"}
    assert body["code"] == code
    assert body["message"]
    assert body["trace_id"] == response.headers["x-trace-id"]
    assert len(body["trace_id"]) == 26
    return body


async def test_every_kind_of_failure_uses_the_one_format(client: AsyncClient) -> None:
    error(await client.get("/nothing"), 404, "INPUT_NOT_FOUND")
    error(await client.delete(HEALTH), 405, "INPUT_INVALID")
    error(await client.post("/test/order", content="{"), 422, "INPUT_INVALID")
    error(await client.get("/test/bug"), 500, "SYSTEM_UNEXPECTED")
    refused = error(await client.get("/test/risk"), 409, "RISK_REFUSED")
    assert refused["message"] == "This order would pass your daily loss limit."
    assert refused["action"] == "Reduce the size."
    assert refused["retryable"] is False
    busy = await client.get("/test/broker")
    assert error(busy, 503, "BROKER_RATE_LIMIT")["retryable"] is True
    assert busy.headers["retry-after"] == "7"


async def test_bad_input_names_the_field_but_never_repeats_the_value(client: AsyncClient) -> None:
    body = error(await client.post("/test/order", json={"quantity": SECRET}), 422, "INPUT_INVALID")
    assert "quantity" in body["message"]
    assert SECRET not in json.dumps(body)


async def test_a_bug_is_logged_with_its_trace_id_but_not_shown(
    client: AsyncClient, output: io.StringIO
) -> None:
    response = await client.get("/test/bug")
    assert SECRET not in response.text
    assert "RuntimeError" not in response.text
    lines = [json.loads(line) for line in output.getvalue().splitlines()]
    failure = next(line for line in lines if "error" in line)
    assert "RuntimeError" in failure["error"]
    assert failure["trace_id"] == response.json()["trace_id"]
    request = next(line for line in lines if line["event"] == "http.request")
    assert (request["path"], request["status"], request["trace_id"]) == (
        "/test/bug",
        500,
        failure["trace_id"],
    )


async def test_each_request_has_its_own_trace_id_and_a_caller_cannot_choose_it(client: AsyncClient) -> None:
    first = await client.get(HEALTH, headers={"X-Trace-Id": "mine"})
    second = await client.get(HEALTH)
    assert len({first.headers["x-trace-id"], second.headers["x-trace-id"], "mine"}) == 3


async def test_an_oversized_request_is_refused(client: AsyncClient) -> None:
    big = json.dumps({"quantity": 1, "padding": "x" * 1000})
    error(await client.post("/test/order", content=big), 413, "INPUT_TOO_LARGE")


async def test_an_oversized_request_that_hides_its_size_is_refused(client: AsyncClient) -> None:
    async def parts() -> AsyncIterator[bytes]:
        for _ in range(100):
            yield b"x" * 100

    error(await client.post("/test/order", content=parts()), 413, "INPUT_TOO_LARGE")


async def test_a_normal_request_still_arrives_whole(client: AsyncClient) -> None:
    async def parts() -> AsyncIterator[bytes]:
        yield b'{"quant'
        yield b'ity": 3}'

    response = await client.post("/test/order", content=parts(), headers={"content-type": "application/json"})
    assert (response.status_code, response.json()) == (200, 3)


async def test_too_frequent_requests_are_refused_until_time_passes(
    client: AsyncClient, clock: SimulatedClock
) -> None:
    for _ in range(LIMIT):
        assert (await client.get("/nothing")).status_code == 404
    refused = await client.get("/nothing")
    assert error(refused, 429, "ACCESS_TOO_MANY_REQUESTS")["retryable"] is True
    wait = int(refused.headers["retry-after"])
    assert wait == 60 // LIMIT
    clock.advance(timedelta(seconds=wait))
    assert (await client.get("/nothing")).status_code == 404
    assert (await client.get("/nothing")).status_code == 429


async def test_one_busy_caller_does_not_block_another(app: FastAPI) -> None:
    def caller(address: str) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=app, client=(address, 1)), base_url="https://test")

    async with caller("10.0.0.1") as busy, caller("10.0.0.2") as other:
        for _ in range(LIMIT + 1):
            last = await busy.get("/nothing")
        assert last.status_code == 429
        assert (await other.get("/nothing")).status_code == 404


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Cookie": "session=1"}],
)
async def test_a_change_from_another_site_is_refused(client: AsyncClient, headers: dict[str, str]) -> None:
    error(await client.post("/test/order", json={"quantity": 1}, headers=headers), 403, "ACCESS_DENIED")


async def test_only_our_own_pages_may_read_answers(client: AsyncClient) -> None:
    ours = await client.post(
        "/test/order", json={"quantity": 1}, headers={"Origin": ORIGIN, "Cookie": "session=1"}
    )
    assert ours.status_code == 200
    assert ours.headers["access-control-allow-origin"] == ORIGIN
    other = await client.get(HEALTH, headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers


async def test_our_own_page_can_read_an_error(client: AsyncClient) -> None:
    for path in ("/test/bug", "/nothing"):
        response = await client.get(path, headers={"Origin": ORIGIN})
        assert response.headers["access-control-allow-origin"] == ORIGIN


async def test_safe_headers_are_on_every_answer(client: AsyncClient) -> None:
    for path in (HEALTH, "/nothing", "/test/bug"):
        headers = (await client.get(path)).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["cache-control"] == "no-store"
        assert "default-src 'none'" in headers["content-security-policy"]


async def test_health_says_only_ok_or_not_ok(client: AsyncClient) -> None:
    response = await client.get(HEALTH)
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


@pytest.mark.parametrize("broken", ["database", "redis"])
async def test_health_notices_a_store_that_does_not_answer(settings: Settings, broken: str) -> None:
    store = getattr(settings, broken).model_copy(update={"port": 1})
    container = build_container(settings.model_copy(update={broken: store}))
    transport = ASGITransport(app=create_app(container))
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        body = error(await client.get(HEALTH), 503, "SYSTEM_UNAVAILABLE")
    await container.close()
    assert body["message"] == "not ok"


async def test_the_database_password_never_reaches_the_log(
    settings: Settings, client: AsyncClient, output: io.StringIO
) -> None:
    password = settings.database.password.get_secret_value()
    logging.getLogger("some.library").error("cannot connect with %s", password)
    assert password not in output.getvalue()
    assert "[removed]" in output.getvalue()


@pytest.mark.parametrize(
    ("web_server", "seen"), [("", "127.0.0.1"), ("10.9.0.0/28", "127.0.0.1"), ("127.0.0.0/28", "203.0.113.7")]
)
async def test_the_real_address_comes_only_from_our_own_web_server(
    settings: Settings, web_server: str, seen: str
) -> None:
    api = settings.api.model_copy(update={"web_server": web_server, "port": 0})
    app = FastAPI()

    @app.get("/")
    async def who(request: Request) -> str:
        return caller_of(request.scope)

    server = uvicorn.Server(uvicorn.Config(app, **server_options(api)))
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        reply = await client.get("/", headers={"X-Forwarded-For": "203.0.113.7"})
    server.should_exit = True
    await running
    assert reply.json() == seen


def test_one_computer_with_many_new_addresses_is_one_caller() -> None:
    """With IPv6 one line has 2 to the power of 64 addresses."""
    one, two, other = "2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1"
    found = [
        caller_of({"client": (address, 1)}) for address in (one, two, other, "192.0.2.4", "::ffff:192.0.2.4")
    ]
    assert found == ["2001:db8:1:2::/64", "2001:db8:1:2::/64", "2001:db8:1:3::/64", "192.0.2.4", "192.0.2.4"]


async def test_the_watcher_from_outside_hears_of_every_problem_but_not_of_its_cause(
    container: Container, client: AsyncClient, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [HealthItem("disk", "Half is free.")]

    looks = 0

    async def look() -> list[HealthItem]:
        nonlocal looks
        looks += 1
        return items

    monkeypatch.setattr(container.operations.health, "run", look)

    async def beat() -> None:
        for name in PROCESSES:
            await container.operations.beat(name)

    everything = "/api/v1/health/everything"
    await beat()
    assert (await client.get(everything)).json() == {"status": "ok"}
    assert (await client.get(everything)).status_code == 200
    assert looks == 1  # a stranger cannot make us work
    clock.advance(timedelta(seconds=31))
    body = error(await client.get(everything), 503, "SYSTEM_UNAVAILABLE")
    assert body["message"] == "not ok"
    clock.advance(timedelta(seconds=16))
    await beat()
    assert (await client.get(everything)).status_code == 200
    clock.advance(timedelta(seconds=16))
    items.append(HealthItem("disk", "5% is free.", ErrorCode.DISK_LOW))
    body = error(await client.get(everything), 503, "SYSTEM_UNAVAILABLE")
    assert "5%" not in str(body)


@pytest.mark.parametrize("where", ["body", "path", "query"])
async def test_the_zero_character_is_refused_before_it_can_break_the_database(
    client: AsyncClient, where: str
) -> None:
    if where == "body":
        reply = await client.post("/test/order", content=b'{"quantity": "a\\u0000"}')
    else:
        reply = await client.get("/test/risk%00" if where == "path" else "/test/risk?name=a%00")
    assert "zero character" in error(reply, 422, "INPUT_INVALID")["message"]


async def test_a_text_about_the_zero_character_is_fine(client: AsyncClient) -> None:
    """Such as the code of an own indicator with a backslash in it."""
    body = b'{"quantity": 3, "note": "\\\\u0000"}'
    assert json.loads(body)["note"] == "\\u0000"
    reply = await client.post("/test/order", content=body, headers={"Content-Type": "application/json"})
    assert reply.json() == 3
