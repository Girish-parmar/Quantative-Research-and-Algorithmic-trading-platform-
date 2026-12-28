"""Secrets are planted in every place that takes one. Then everything that stays behind is searched for them.

What stays behind: the log, the whole database, Redis, every file, and every answer to the browser.
The browser itself and the built pages are searched by the browser tests.
"""

import io
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Services
from httpx import AsyncClient, Response
from integration_helpers import Person, browser, close_network
from pydantic import SecretStr
from redis.asyncio import Redis

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, build_container
from quantdesk.brokers.service import label
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Mode
from quantdesk.core.logging import configure_logging, forget_secrets
from quantdesk.notifications.channels import TelegramChannel
from quantdesk.notifications.errors import ChannelError

API = "/api/v1"


def plant(kind: str) -> str:
    return f"planted-{kind}-{secrets.token_hex(12)}"


@pytest.fixture
def log(settings: Settings) -> Iterator[io.StringIO]:
    """The same log as the real programs write, with every line that a library can write."""
    root = logging.getLogger()
    before, level = root.handlers[:], root.level
    written = io.StringIO()
    configure_logging("DEBUG", code_version="test", mode="paper", stream=written)
    yield written
    root.handlers[:] = before
    root.setLevel(level)
    forget_secrets()


@pytest.fixture
def planted(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The secrets of the settings. No name outside this computer has an address."""
    close_network(monkeypatch)
    admin = settings.database.admin_password
    assert admin is not None
    return {
        "database password": settings.database.password.get_secret_value(),
        "password of the database owner": admin.get_secret_value(),
        "master key": settings.security.master_key.get_secret_value(),
        "telegram": f"4242:{plant('telegram')}",
        "email": plant("email"),
    }


@pytest.fixture
async def box(
    settings: Settings, planted: dict[str, str], clock: SimulatedClock, database: object, redis: Redis
) -> AsyncIterator[Container]:
    messages = {
        "telegram_token": SecretStr(planted["telegram"]),
        "email_password": SecretStr(planted["email"]),
    }
    told = settings.notifications.model_copy(update=messages)
    wide = settings.api.model_copy(update={"requests_per_minute": 10_000})
    built = build_container(settings.model_copy(update={"notifications": told, "api": wide}), clock)
    yield built
    await built.close()


async def _content(redis: Redis) -> str:
    """As it is saved. Short texts are readable in it, and so are long ones without repeats."""
    return " ".join([f"{key!r} {await redis.dump(key)!r}" async for key in redis.scan_iter()])


async def test_no_planted_secret_stays_behind(
    box: Container,
    planted: dict[str, str],
    log: io.StringIO,
    clock: SimulatedClock,
    redis: Redis,
    services: Services,
    tmp_path: Path,
) -> None:
    answers: list[str] = []
    app = create_app(box)

    async def ask(
        client: AsyncClient, method: str, path: str, status: int | None = None, **more: Any
    ) -> Response:
        reply = await client.request(method, f"{API}/{path}", **more)
        answers.append(f"{reply.text} {[(n, v) for n, v in reply.headers.items() if n != 'set-cookie']}")
        assert status is None or reply.status_code == status, reply.text
        return reply

    # a person joins and signs in
    password = planted["password"] = plant("password")
    token = planted["invitation"] = (await box.access.invite("Olive", Role.OWNER)).token
    client = browser(app)
    started = await client.post(
        f"{API}/auth/invitation/start", json={"token": token}
    )  # shown once, on purpose
    phone = planted["phone"] = started.json()["code_secret"]
    olive = Person("Olive", phone, client, clock)
    body = {"token": token, "password": password, "code": olive.code()}
    await ask(client, "POST", "auth/invitation/finish", 200, json=body)
    clock.advance(timedelta(seconds=30))
    login = {"name": "Olive", "password": password, "code": olive.code()}
    await ask(client, "POST", "auth/login", 200, json=login)
    planted["session"] = client.cookies["__Host-session"]

    # mistakes that people make: the password in the wrong field, twice, or in the address
    stranger = browser(app)
    for wrong in (
        login | {"name": password, "password": "Olive"},
        login | {"code": password},
        login | {password: "x"},
        {"name": "Olive", "password": [password]},
        password,
    ):
        assert (await ask(stranger, "POST", "auth/login", json=wrong)).status_code in {403, 422}
    await ask(stranger, "POST", "auth/login", 422, content=f'{{"name": "Olive", "password": "{password}", }}')
    await ask(stranger, "GET", f"auth/me?password={password}&token={planted['session']}", 401)
    await ask(client, "GET", "users/me", 200, headers={"Authorization": f"Bearer {planted['session']}"})

    # the keys of a broker: refused, then stored as if the broker had said yes
    keys = {"key": plant("key"), "secret": plant("secret")}
    planted |= {"key of the broker": keys["key"], "secret of the broker": keys["secret"]}
    owner = (await box.access.accounts())[0].user_id
    account = (await box.portfolio.open_account("Paper", Mode.PAPER, by=owner)).id
    connect = f"brokers/{account}"
    refused = await ask(client, "PUT", connect, json={"broker": "alpaca", "login": keys})
    assert refused.json()["code"] == "BROKER_DOWN"  # so nothing left this computer
    assert (await ask(client, "PUT", connect, json={"broker": keys["secret"], "login": keys})).is_error
    swapped = {"broker": "alpaca", "login": {keys["secret"]: "key"}}
    assert (await ask(client, "PUT", connect, json=swapped)).is_error
    await box.secrets.save(label(account), json.dumps(keys), by=owner)
    assert json.loads(await box.secrets.read(label(account))) == keys
    for path in (
        "brokers",
        f"{connect}/status",
        "settings",
        "audit",
        "users",
        "operations/health",
        "auth/session",
    ):
        await ask(client, "GET", path)

    # a message that cannot be sent, from the real channel. Its address contains the token.
    for transport in (None, httpx.MockTransport(lambda _: httpx.Response(500))):
        with pytest.raises(ChannelError):
            await TelegramChannel(SecretStr(planted["telegram"]), transport).send("1", "t", "x")
    await ask(client, "POST", "notifications/test")

    # the database is gone, and an error that names everything
    away = box.settings.database.model_copy(update={"port": 1})
    lost = build_container(box.settings.model_copy(update={"database": away}), clock)
    assert (await ask(browser(create_app(lost)), "POST", "auth/login", json=login)).status_code >= 500
    await lost.close()
    known = {
        name: text for name, text in planted.items() if name not in {"password", "invitation", "session"}
    }
    try:
        raise RuntimeError(json.dumps(known))
    except RuntimeError:
        logging.getLogger("quantdesk").exception("a careless line with %s", known)

    dump = services.compose(
        "exec", "-T", "postgres", "sh", "-c", 'pg_dump --inserts -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    )
    places = {
        "the log": log.getvalue(),
        "the database": dump,
        "Redis": await _content(redis),
        "the answers": "\n".join(answers),
        **{
            str(f.relative_to(tmp_path)): f.read_bytes().decode("latin-1")
            for f in tmp_path.rglob("*")
            if f.is_file()
        },
    }
    # the search itself works: each place has what belongs there
    assert "http.failed" in places["the log"]
    assert "careless" in places["the log"]
    assert "INSERT INTO public.stored_secrets" in dump
    assert "Olive" in dump
    assert "Olive" in places["the answers"]
    found = [
        f"{name} in {place}"
        for place, text in places.items()
        for name, secret in planted.items()
        if secret in text
    ]
    assert found == []
    await client.aclose()
    await stranger.aclose()


def test_no_route_takes_a_secret_in_its_address(settings: Settings, clock: SimulatedClock) -> None:
    """An address ends up in logs and in the history of the browser."""
    paths = create_app(build_container(settings, clock)).openapi()["paths"]
    names = {
        part["name"]
        for path in paths.values()
        for route in path.values()
        for part in route.get("parameters", [])
        if part["in"] in {"path", "query"}
    }
    assert "account_id" in names
    assert not [n for n in names if re.search("password|token|secret|code|login|(^|_)key_id", n)]
