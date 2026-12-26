import io
import json
import logging
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import BaseModel

from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import (
    ApiSettings,
    DatabaseSettings,
    LoggingSettings,
    RedisSettings,
    Settings,
    TradingSettings,
)
from quantdesk.core.domain import Mode
from quantdesk.core.errors import BrokerError, ErrorCode, RiskError
from quantdesk.core.logging import configure_logging

ORIGIN = "http://127.0.0.1:5173"
SECRET = "planted-secret"  # noqa: S105
LIMIT = 20
HEALTH = "/api/v1/health"


class Order(BaseModel):
    quantity: int


@pytest.fixture
def settings(database_settings: DatabaseSettings, redis_settings: RedisSettings) -> Settings:
    return Settings(
        trading=TradingSettings(mode=Mode.PAPER, live_enabled=False),
        database=database_settings,
        redis=redis_settings,
        api=ApiSettings(
            host="127.0.0.1",
            port=8000,
            max_request_bytes=1000,
            requests_per_minute=LIMIT,
            allowed_origins=(ORIGIN,),
        ),
        logging=LoggingSettings(level="INFO"),
    )


@pytest.fixture
async def container(settings: Settings, clock: SimulatedClock) -> AsyncIterator[Container]:
    built = replace(build_container(settings), clock=clock)
    yield built
    await built.close()


@pytest.fixture
def app(container: Container) -> FastAPI:
    app = create_app(container)

    @app.get("/test/bug")
    async def bug() -> None:
        raise RuntimeError(SECRET)

    @app.get("/test/risk")
    async def risk() -> None:
        raise RiskError("This order would pass your daily loss limit.", action="Reduce the size.")

    @app.get("/test/broker")
    async def broker() -> None:
        raise BrokerError("The broker is busy.", code=ErrorCode.BROKER_RATE_LIMIT, retry_after=7)

    @app.post("/test/order")
    async def order(order: Order) -> int:
        return order.quantity

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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
        return AsyncClient(transport=ASGITransport(app=app, client=(address, 1)), base_url="http://test")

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
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        body = error(await client.get(HEALTH), 503, "SYSTEM_UNAVAILABLE")
    await container.close()
    assert body["message"] == "not ok"


async def test_only_the_health_route_is_public(container: Container) -> None:
    """Interactive documentation is off. Each later route must be added here on purpose."""
    paths = {getattr(route, "path", "") for route in create_app(container).routes}
    assert paths == {HEALTH}


async def test_the_database_password_never_reaches_the_log(
    settings: Settings, client: AsyncClient, output: io.StringIO
) -> None:
    password = settings.database.password.get_secret_value()
    logging.getLogger("some.library").error("cannot connect with %s", password)
    assert password not in output.getvalue()
    assert "[removed]" in output.getvalue()
