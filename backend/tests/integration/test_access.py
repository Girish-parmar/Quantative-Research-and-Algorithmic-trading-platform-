import base64
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from integration_helpers import PASSWORD, Person, browser
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.errors import PersonRuleError, SecretUnreadableError
from quantdesk.access.models import Role
from quantdesk.apps.api import create_app, run_command
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import DatabaseSettings
from quantdesk.core.database import Database, database_url, metadata

AUTH = "/api/v1/auth"


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


async def join(app: FastAPI, container: Container, name: str, role: Role, clock: SimulatedClock) -> Person:
    """Accept an invitation the way a person does it, then sign in."""
    token = (await container.access.invite(name, role)).token
    client = browser(app)
    started = await client.post(f"{AUTH}/invitation/start", json={"token": token})
    person = Person(name, started.json()["code_secret"], client, clock)
    body = {"token": token, "password": PASSWORD, "code": person.code()}
    assert (await client.post(f"{AUTH}/invitation/finish", json=body)).status_code == 200
    clock.advance(timedelta(seconds=30))
    assert (await login(person)).status_code == 200
    return person


async def login(person: Person, password: str = PASSWORD, code: str | None = None) -> Response:
    person.browser.cookies.clear()
    body = {"name": person.name, "password": password, "code": code or person.code()}
    return await person.browser.post(f"{AUTH}/login", json=body)


@pytest.fixture
async def owner(app: FastAPI, container: Container, clock: SimulatedClock) -> AsyncIterator[Person]:
    person = await join(app, container, "Olive", Role.OWNER, clock)
    yield person
    await person.browser.aclose()


async def me(client: AsyncClient) -> int:
    return (await client.get(f"{AUTH}/me")).status_code


async def test_sign_in_then_sign_out(owner: Person) -> None:
    reply = await owner.browser.get(f"{AUTH}/me")
    assert reply.json()["name"] == "Olive"
    assert reply.json()["role"] == "owner"
    old = dict(owner.browser.cookies)
    assert (await owner.browser.post(f"{AUTH}/logout")).status_code == 200
    owner.browser.cookies.update(old)
    assert await me(owner.browser) == 401


async def test_a_page_can_ask_who_is_there_and_which_mode_it_is(owner: Person, app: FastAPI) -> None:
    """Not being signed in is a normal answer here, not an error."""
    async with browser(app) as stranger:
        answer = (await stranger.get("/api/v1/auth/session")).json()
        assert answer == {"mode": "paper", "prices": "alpaca", "person": None}
    found = (await owner.browser.get("/api/v1/auth/session")).json()
    assert (found["mode"], found["person"]["name"]) == ("paper", owner.name)


async def test_the_cookie_is_protected(owner: Person, clock: SimulatedClock) -> None:
    clock.advance(timedelta(seconds=30))
    cookie = (await login(owner)).headers["set-cookie"]
    for part in ("__Host-session=", "HttpOnly", "Secure", "SameSite=strict", "Path=/"):
        assert part in cookie
    assert "Domain" not in cookie


async def test_every_wrong_part_gives_the_same_answer(owner: Person, clock: SimulatedClock) -> None:
    clock.advance(timedelta(seconds=30))
    stranger = Person("Nobody", owner.secret, owner.browser, clock)
    answers = [
        await login(owner, "wrong password!"),
        await login(owner, code="000000"),
        await login(stranger),
    ]
    bodies = [{k: v for k, v in answer.json().items() if k != "trace_id"} for answer in answers]
    assert bodies[0] == bodies[1] == bodies[2]
    assert {answer.status_code for answer in answers} == {403}


async def test_a_code_works_once(owner: Person) -> None:
    assert (await login(owner)).status_code == 403  # the same 30 seconds as the first login


async def test_five_wrong_tries_lock_the_login_for_15_minutes(owner: Person, clock: SimulatedClock) -> None:
    for _ in range(5):
        clock.advance(timedelta(seconds=30))
        assert (await login(owner, "wrong password!")).status_code == 403
    clock.advance(timedelta(seconds=30))
    assert (await login(owner)).status_code == 403
    clock.advance(timedelta(minutes=15))
    assert (await login(owner)).status_code == 200


async def test_a_session_ends_when_unused_and_always_after_12_hours(
    owner: Person, clock: SimulatedClock
) -> None:
    clock.advance(timedelta(minutes=29))
    assert await me(owner.browser) == 200
    for _ in range(24):  # 24 times 28 minutes, plus 29, is 11 hours 41 minutes
        clock.advance(timedelta(minutes=28))
        assert await me(owner.browser) == 200
    clock.advance(timedelta(minutes=28))
    assert await me(owner.browser) == 401  # 12 hours have passed
    assert (await login(owner)).status_code == 200
    clock.advance(timedelta(minutes=31))
    assert await me(owner.browser) == 401


async def test_a_sensitive_change_asks_for_a_new_code(owner: Person, clock: SimulatedClock) -> None:
    path, body = "/api/v1/settings/system/orders.allow_market_orders", {"value": False}
    assert (await owner.browser.put(path, json=body)).status_code == 200
    clock.advance(timedelta(minutes=11))
    refused = await owner.browser.put(path, json=body)
    assert (refused.status_code, refused.json()["code"]) == (403, "ACCESS_CONFIRM_NEEDED")
    assert (await owner.browser.post(f"{AUTH}/confirm", json={"code": "000000"})).status_code == 403
    assert (await owner.browser.post(f"{AUTH}/confirm", json={"code": owner.code()})).status_code == 200
    assert (await owner.browser.put(path, json=body)).status_code == 200


async def test_a_stolen_session_cannot_guess_the_code(owner: Person, clock: SimulatedClock) -> None:
    for _ in range(5):
        await owner.browser.post(f"{AUTH}/confirm", json={"code": "000000"})
    clock.advance(timedelta(seconds=30))
    assert (await owner.browser.post(f"{AUTH}/confirm", json={"code": owner.code()})).status_code == 403


async def test_an_invitation_works_once_and_expires(
    app: FastAPI, container: Container, owner: Person, clock: SimulatedClock
) -> None:
    token = (await container.access.invite("Vera", Role.VIEWER)).token
    client = browser(app)
    secret = (await client.post(f"{AUTH}/invitation/start", json={"token": token})).json()["code_secret"]
    vera = Person("Vera", secret, client, clock)
    weak = {"token": token, "password": "short", "code": vera.code()}
    assert (await client.post(f"{AUTH}/invitation/finish", json=weak)).status_code == 422
    good = {"token": token, "password": PASSWORD, "code": vera.code()}
    assert (await client.post(f"{AUTH}/invitation/finish", json=good | {"code": "000000"})).status_code == 403
    assert (await client.post(f"{AUTH}/invitation/finish", json=good)).status_code == 200
    assert (await client.post(f"{AUTH}/invitation/start", json={"token": token})).status_code == 403
    late = (await container.access.invite("Late", Role.VIEWER)).token
    clock.advance(timedelta(hours=25))
    assert (await client.post(f"{AUTH}/invitation/start", json={"token": late})).status_code == 403


async def test_there_can_be_only_one_owner(container: Container, owner: Person) -> None:
    with pytest.raises(Exception, match="owner"):
        await container.access.invite("Second", Role.OWNER)


async def test_stored_secrets_can_be_read_back_only_with_the_key(container: Container) -> None:
    await container.secrets.save("alpaca:paper", "PLANTED-BROKER-KEY", by=uuid4())
    assert await container.secrets.read("alpaca:paper") == "PLANTED-BROKER-KEY"
    await container.secrets.save("alpaca:paper", "NEW-KEY", by=uuid4())
    assert await container.secrets.read("alpaca:paper") == "NEW-KEY"
    await container.secrets.delete("alpaca:paper")
    with pytest.raises(SecretUnreadableError):
        await container.secrets.read("alpaca:paper")


async def test_the_database_holds_no_readable_secret(
    container: Container, owner: Person, database_settings: DatabaseSettings
) -> None:
    token = (await container.access.invite("Vera", Role.VIEWER)).token
    await container.access.start_invitation(token)
    await container.secrets.save("alpaca:paper", "PLANTED-BROKER-KEY", by=uuid4())
    session = owner.browser.cookies["__Host-session"]
    engine = create_engine(database_url(database_settings, admin=True))
    with engine.connect() as connection:
        content = "".join(
            str(row[0])
            for table in metadata.sorted_tables
            for row in connection.execute(text(f"select t::text from {table.name} t"))  # noqa: S608
        )
    engine.dispose()
    assert "Olive" in content
    raw_code = base64.b32decode(owner.secret)
    planted = [
        PASSWORD.encode(),
        owner.secret.encode(),
        raw_code,
        session.encode(),
        token.encode(),
        b"PLANTED-BROKER-KEY",
    ]
    for secret in planted:
        forms = (secret.decode("latin-1"), secret.hex(), base64.b64encode(secret).decode())
        assert not any(form in content for form in forms)


@pytest.mark.parametrize(
    "command",
    [
        "update audit_events set outcome = 'x'",
        "delete from audit_events",
        "truncate audit_events",
        "drop table audit_events",
        "alter table audit_events disable trigger all",
        "set role quantdesk",
        "update setting_changes set new_value = 'x'",
        "delete from setting_changes",
    ],
)
async def test_the_app_cannot_change_or_delete_the_audit_trail(database: Database, command: str) -> None:
    with pytest.raises(ProgrammingError, match=r"permission denied|must be owner"):
        async with database.transaction() as session:
            await session.execute(text(command))


async def test_the_app_cannot_give_itself_more_rights(database: Database) -> None:
    """PostgreSQL only warns about this command, so the result is checked."""
    async with database.transaction() as session:
        await session.execute(text("grant update, delete on audit_events to quantdesk_app"))
        for right in ("update", "delete", "truncate"):
            query = text("select has_table_privilege('quantdesk_app', 'audit_events', :right)")
            assert await session.scalar(query, {"right": right}) is False


async def test_every_change_and_refusal_is_audited(container: Container, owner: Person) -> None:
    await owner.browser.put("/api/v1/settings/personal/display.currency", json={"value": "INR"})
    await owner.browser.put("/api/v1/settings/personal/display.currency", json={"value": "PLANTED"})
    trace = (await owner.browser.get("/nothing")).headers["x-trace-id"]
    events = (await owner.browser.get("/api/v1/audit")).json()
    path = "PUT /api/v1/settings/personal/display.currency"
    outcomes = [e["outcome"] for e in events if e["action"] == path]
    assert outcomes == ["PARAM_OUT_OF_RANGE", "started", "200", "started"]
    assert {e["user_id"] for e in events if e["action"] == path} == {events[0]["user_id"]}
    assert events[0]["user_id"] is not None
    assert events[0]["address"] == "127.0.0.1"
    assert "PLANTED" not in str(events)
    assert trace not in {e["trace_id"] for e in events}


async def test_a_change_does_not_run_when_it_cannot_be_audited(
    app: FastAPI, container: Container, owner: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise ConnectionError

    monkeypatch.setattr(container.audit, "record", broken)
    reply = await owner.browser.put("/api/v1/settings/personal/display.currency", json={"value": "INR"})
    assert reply.status_code == 500
    monkeypatch.undo()
    settings = (await owner.browser.get("/api/v1/settings")).json()
    assert next(s["value"] for s in settings if s["key"] == "display.currency") == "USD"


async def test_login_tries_have_their_own_limit(container: Container, clock: SimulatedClock) -> None:
    container.settings.security.__dict__["logins_per_minute"] = 3
    async with browser(create_app(container)) as client:
        body = {"name": "x", "password": "y", "code": "000000"}
        replies = [(await client.post(f"{AUTH}/login", json=body)).status_code for _ in range(4)]
    assert replies == [403, 403, 403, 429]


async def test_very_long_input_is_refused(app: FastAPI, owner: Person) -> None:
    assert (await login(owner, "x" * 500)).status_code == 422


async def test_the_first_owner_is_made_on_the_command_line(
    container: Container, app: FastAPI, clock: SimulatedClock, capsys: pytest.CaptureFixture[str]
) -> None:
    await run_command(container, "create-owner", "Olive")
    token = capsys.readouterr().out.split("Token: ")[1].split()[0]
    async with browser(app) as client:
        reply = await client.post(f"{AUTH}/invitation/start", json={"token": token})
        assert reply.json()["name"] == "Olive"
    with pytest.raises(PersonRuleError, match="owner"):
        await run_command(container, "create-owner", "Second")


async def test_a_lost_phone_is_replaced_on_the_command_line(container: Container, owner: Person) -> None:
    await run_command(container, "reset-login", "olive")
    assert await me(owner.browser) == 401
    with pytest.raises(PersonRuleError, match="exist"):
        await run_command(container, "reset-login", "nobody")
