"""Sends SQL, scripts, very long text and strange numbers into every input of every route.

The routes and their inputs come from the description of the API, so a new one is tested by itself.
Nothing here can reach the network.
"""

import json
import re
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from engine_samples import compare, rules
from fastapi import FastAPI
from integration_helpers import add_share, browser, close_network, sign_in
from sqlalchemy import text

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Mode

LONG = 200_000
TEXTS = {
    "sql": "x'; DROP TABLE users; --",
    "sql number": "0 OR 1=1) UNION SELECT password_hash FROM users --",
    "script": "<script>alert(document.cookie)</script>",
    "nothing": "",
    "zero byte": "a\x00b",
    "half a letter": "\ud800",
    "path": "../../../../etc/passwd",
    "template": "${7*7}{{7*7}}%s%n",
    "wrong way round": "abc\u202egnp.exe",
    "long": "A" * LONG,
}
NUMBERS = {
    "huge": 10**400,
    "below zero": -(10**30),
    "not a number": float("nan"),
    "endless": float("inf"),
    "tiny": 1e-320,
    "text": "1e999999",
}
METHODS = {"get", "post", "put", "patch", "delete"}


@pytest.fixture
def app(settings: Settings, clock: SimulatedClock, database: object) -> Iterator[FastAPI]:
    wide = settings.api.model_copy(update={"max_request_bytes": 1_048_576, "requests_per_minute": 100_000})
    often = settings.security.model_copy(update={"logins_per_minute": 100_000, "max_people": 1000})
    box = build_container(settings.model_copy(update={"api": wide, "security": often}), clock)
    app = create_app(box)
    app.state.box = box
    yield app


@pytest.fixture(autouse=True)
def closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No name outside this computer has an address."""
    close_network(monkeypatch)


class Shapes:
    """Makes a request that fits the description, with places where something else can be put."""

    def __init__(self, description: dict[str, Any], known: dict[str, str]) -> None:
        self._parts = description["components"]["schemas"]
        self._known = known
        """Things that really exist, by the name of their field. So a bad text gets further."""

    def of(self, schema: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in schema or "anyOf" in schema or "oneOf" in schema:
            if "$ref" in schema:
                schema = self._parts[schema["$ref"].rsplit("/", 1)[1]]
            else:
                schema = (schema.get("anyOf") or schema["oneOf"])[0]
        return schema

    def value(self, schema: dict[str, Any], depth: int = 0, name: str = "") -> Any:
        if name in self._known:
            return self._known[name]
        schema = self.of(schema)
        if "const" in schema or "enum" in schema:
            return schema.get("const", schema.get("enum", [None])[0])
        kind = schema.get("type")
        if kind == "object":
            fields = schema.get("properties", {}) if depth < 6 else {}
            return {name: self.value(part, depth + 1, name) for name, part in fields.items()}
        if kind == "array":
            return [self.value(schema["items"], depth + 1)] if schema.get("items") and depth < 6 else []
        if kind in {"integer", "number"}:
            return schema.get("minimum", 1)
        if kind == "boolean":
            return True
        return _text(schema)


def _text(schema: dict[str, Any]) -> str:
    known = {"uuid": str(uuid4()), "date": "2024-12-02", "date-time": "2024-12-02T15:00:00Z"}
    pattern = str(schema.get("pattern", ""))
    if "\\d" in pattern:
        return "100"
    return known.get(schema.get("format", ""), "A" * max(int(schema.get("minLength", 1)), 1))


def places(value: Any, way: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """Every field that holds one text or number."""
    if isinstance(value, dict):
        for name, part in value.items():
            yield from places(part, (*way, name))
    elif isinstance(value, list):
        for number, part in enumerate(value):
            yield from places(part, (*way, number))
    else:
        yield way, value


def with_change(value: Any, way: tuple[Any, ...], new: Any) -> Any:
    if not way:
        return new
    first, *rest = way
    if isinstance(value, dict):
        return {k: with_change(v, tuple(rest), new) if k == first else v for k, v in value.items()}
    return [with_change(v, tuple(rest), new) if k == first else v for k, v in enumerate(value)]


def examples(share: str) -> dict[str, Any]:
    """Where the description cannot say what a good request is."""
    bar = "2024-12-02,100,101,99,100,1000"
    return {
        "/api/v1/strategies": rules(),
        "/api/v1/strategies/check": rules(),
        "/api/v1/scans": {
            "name": "Mine", "condition": compare({"price": "close"}, ">", 1), "instrument_ids": [share],
            "timeframe": "1d", "source": "sample", "prices": "raw",
        },
        "/api/v1/indicators/formulas": {"name": "mine", "text": "close - open", "definitions": []},
        "/api/v1/parameters/formula/check": {"text": "a + 1", "names": ["a"]},
        "/api/v1/brokers/{account_id}": {"broker": "simulated", "login": {"cash": "100"}},
        "/api/v1/users": {"name": "victor", "role": "viewer"},
        "/api/v1/instruments": {
            "symbol": "NEWS", "name": "News", "kind": "share", "exchange": "NYSE", "since": "2020-01-02",
        },
        "/api/v1/settings/personal/{key}": {"value": "Asia/Kolkata"},
        "/api/v1/data/files": {
            "instrument_id": share, "timeframe": "1d", "start": "2024-12-02T00:00:00Z",
            "end": "2024-12-03T00:00:00Z", "time_zone": "America/New_York", "adjustment": "raw",
            "text": f"date,open,high,low,close,volume\n{bar}\n", "accept_reason": "a test",
        },
    }  # fmt: skip


def questions(
    path: str, about: dict[str, Any], shapes: Shapes, example: Any
) -> Iterator[tuple[str, dict[str, Any]]]:
    """One good request, and one for each input and each bad value."""
    asked = about.get("parameters", [])
    good = {
        part["name"]: shapes.value(part["schema"], 0, part["name"])
        for part in asked
        if part["in"] != "header"
    }
    inside = {part["name"] for part in asked if part["in"] == "path"}
    heads = {part["name"]: str(uuid4()) for part in asked if part["in"] == "header"}
    body_schema = about.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
    body = (example or shapes.value(body_schema)) if body_schema else None

    def request(values: dict[str, Any], content: Any, **head: str) -> dict[str, Any]:
        where = path
        for name in inside:
            quoted = str(values[name]).encode("utf-8", "replace")[:3000]
            where = where.replace("{" + name + "}", "".join(f"%{byte:02X}" for byte in quoted) or "%20")
        rest = {k: _plain(v) for k, v in values.items() if k not in inside}
        found: dict[str, Any] = {"url": where, "params": rest, "headers": heads | head}
        if content is not None:
            found["content"] = json.dumps(content).encode()
            found["headers"]["Content-Type"] = "application/json"
        return found

    yield "good", request(good, body)
    for name in good:
        for title, bad in {**TEXTS, **NUMBERS}.items():
            yield f"{name}: {title}", request({**good, name: _short(bad)}, body)
    for way, _ in places(body):
        for title, bad in {**TEXTS, **NUMBERS}.items():
            yield f"{'.'.join(map(str, way))}: {title}", request(good, with_change(body, way, bad))
    for name in heads:
        for title in ("sql", "script", "nothing", "path", "long"):
            yield f"{name}: {title}", request(good, body, **{name: _short(TEXTS[title])})
    if body is not None:
        for title, whole in {"a list": [], "a text": "x", "nothing": None, "deep": _deep()}.items():
            yield f"whole body: {title}", request(good, whole if whole is not None else 0)


def _plain(value: Any) -> Any:
    first = value[0] if isinstance(value, list) and value else value
    return str(first).encode("utf-8", "replace").decode()


def _short(value: Any) -> Any:
    """An address of a page can only be so long."""
    return value[:30_000] if isinstance(value, str) else value


def _deep() -> Any:
    found: Any = "x"
    for _ in range(300):
        found = {"all": [found]}
    return found


async def test_no_input_of_any_route_breaks_the_app(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    box: Container = app.state.box
    owner = (await box.access.invite("olive", Role.OWNER)).user_id
    account = await box.portfolio.open_account("Paper", Mode.PAPER, by=owner)
    share = str(await add_share(box))
    known = {"account_id": str(account.id), "instrument_id": share, "symbol": "ACME"}
    known["key"], given = "display.time_zone", examples(share)
    description = app.openapi()
    shapes, wrong, count = Shapes(description, known), [], 0
    client = browser(app)
    for path, methods in description["paths"].items():
        for method, about in methods.items():
            if method not in METHODS:
                continue
            for title, request in questions(path, about, shapes, given.get(path)):
                if "/auth/" in path or "/users" in path or count % 400 == 0:  # these may end the session
                    client.cookies.set("__Host-session", await sign_in(box, owner))
                reply = await client.request(method, **request)
                count += 1
                if path == "/api/v1/health/everything":
                    continue  # no other program runs here, so "not ok" is right
                problem = _wrong(reply.status_code, dict(reply.headers), reply.text)
                if problem:
                    wrong.append(f"{method.upper()} {path} | {title} | {problem} | {reply.text[:200]}")
    async with box.database.transaction() as session:
        names = list(await session.scalars(text("select name from users")))
    assert "olive" in names  # and the ones that were invited here
    assert len(names) > 1
    await client.aclose()
    await box.close()
    assert count > 1000
    assert not wrong, f"{len(wrong)} of {count}:\n" + "\n".join(_shortest(wrong))


def _wrong(status: int, headers: dict[str, str], body: str) -> str:
    if status >= 500 and ('"SYSTEM_' in body or '"code":' not in body):
        return str(status)
    if "root:x:" in body or "$argon2" in body:
        return "says too much"
    if "text/html" in headers.get("content-type", ""):
        return "a page"
    return "" if headers.get("x-content-type-options") == "nosniff" else "without its safe headers"


def _shortest(wrong: list[str]) -> list[str]:
    """One line for each route and field."""
    first = {re.sub(r": [^|]*\|", "|", line, count=1).split(" | 5")[0]: line for line in reversed(wrong)}
    return sorted(first.values())[:80]
