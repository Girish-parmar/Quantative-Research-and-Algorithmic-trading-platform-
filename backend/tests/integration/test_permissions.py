"""Tries every route as nobody, viewer, trader and owner. A new route fails here until it is listed."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import AsyncClient
from integration_helpers import browser
from sqlalchemy import update

from quantdesk.access.crypto import new_token, token_hash
from quantdesk.access.models import ROLE_PERMISSIONS, Role
from quantdesk.access.repository import SessionRow, UserRow
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Permission, requires

P = Permission
EXPECTED = {
    "GET /api/v1/health": P.PUBLIC,
    "POST /api/v1/auth/login": P.PUBLIC,
    "POST /api/v1/auth/invitation/start": P.PUBLIC,
    "POST /api/v1/auth/invitation/finish": P.PUBLIC,
    "POST /api/v1/auth/logout": P.SIGNED_IN,
    "POST /api/v1/auth/confirm": P.SIGNED_IN,
    "GET /api/v1/auth/me": P.SIGNED_IN,
    "GET /api/v1/audit": P.READ_AUDIT,
    "GET /api/v1/settings": P.SIGNED_IN,
    "GET /api/v1/settings/{key}/history": P.SIGNED_IN,
    "PUT /api/v1/settings/personal/{key}": P.SIGNED_IN,
    "PUT /api/v1/settings/system/{key}": P.MANAGE_SYSTEM,
}


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


def routes(app: FastAPI) -> dict[str, object]:
    """Every address, also inside included routers and mounted applications."""
    return {
        f"{method} {route.path}": getattr(route.endpoint, "permission", None)
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ("MOUNT",)
    }


async def test_the_table_lists_every_route_and_its_permission(app: FastAPI) -> None:
    assert routes(app) == EXPECTED


async def sign_in(container: Container, user_id: UUID) -> str:
    """Prepare a session in the database, to keep these tests fast. The real login is in test_access."""
    token, now = new_token(), container.clock.now()
    async with container.database.transaction() as session:
        await session.execute(update(UserRow).where(UserRow.id == user_id).values(status="active"))
        times = {"created_at": now, "last_seen_at": now, "confirmed_at": now}
        session.add(SessionRow(id=uuid4(), token_hash=token_hash(token), user_id=user_id, **times))
    return token


@pytest.fixture
async def clients(app: FastAPI, container: Container) -> AsyncIterator[dict[Role | None, AsyncClient]]:
    """Real sessions, made directly to keep this test fast."""
    people: dict[Role | None, AsyncClient] = {None: browser(app, "10.0.0.9")}
    for number, role in enumerate(Role):
        user_id = (await container.access.invite(role.value, role)).user_id
        people[role] = browser(app, f"10.0.0.{number}")
        people[role].cookies.set("__Host-session", await sign_in(container, user_id))
    yield people
    for client in people.values():
        await client.aclose()


@pytest.mark.parametrize("name", sorted(EXPECTED))
async def test_each_route_refuses_everyone_without_its_permission(
    clients: dict[Role | None, AsyncClient], name: str
) -> None:
    method, path = name.split(" ")
    path = path.replace("{key}", "display.currency").replace("{user_id}", str(uuid4()))
    permission = EXPECTED[name]
    for role, client in clients.items():
        reply = await client.request(method, path, json={})
        refused = reply.json()["code"] in {"LOGIN_EXPIRED", "ACCESS_DENIED"} if reply.is_error else False
        may = permission is P.PUBLIC or (role is not None and permission in ROLE_PERMISSIONS[role])
        assert refused != may, (role, reply.text)
        if not may:
            assert reply.status_code == (401 if role is None else 403)


async def test_a_route_without_a_permission_is_closed(
    app: FastAPI, clients: dict[Role | None, AsyncClient]
) -> None:
    @app.get("/forgotten")
    async def forgotten() -> str:
        return "open"

    for client in clients.values():
        assert (await client.get("/forgotten")).status_code == 403


async def test_a_viewer_cannot_trade_or_change_limits(
    app: FastAPI, clients: dict[Role | None, AsyncClient]
) -> None:
    """The real order and limit routes come later (T061, T051). These stand in for them."""

    @app.post("/stand-in/order")
    @requires(P.TRADE)
    async def order() -> str:
        return "done"

    @app.post("/stand-in/limit")
    @requires(P.CHANGE_LIMITS)
    async def limit() -> str:
        return "done"

    expected = {None: (401, 401), Role.VIEWER: (403, 403), Role.TRADER: (200, 403), Role.OWNER: (200, 200)}
    for role, statuses in expected.items():
        replies = [await clients[role].post(f"/stand-in/{name}") for name in ("order", "limit")]
        assert tuple(reply.status_code for reply in replies) == statuses, role
