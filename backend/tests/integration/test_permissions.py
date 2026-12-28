"""Tries every route as nobody, viewer, trader and owner. A new route fails here until it is listed."""

import re
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.routing import APIWebSocketRoute, iter_route_contexts
from httpx import AsyncClient
from integration_helpers import browser, sign_in

from quantdesk.access.models import ROLE_PERMISSIONS, Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Permission, requires

P = Permission
EXPECTED = {
    "GET /api/v1/health": P.PUBLIC,
    "GET /api/v1/health/everything": P.PUBLIC,
    "WEBSOCKET /api/v1/updates": P.VIEW,
    "POST /api/v1/auth/login": P.PUBLIC,
    "POST /api/v1/auth/invitation/start": P.PUBLIC,
    "POST /api/v1/auth/invitation/finish": P.PUBLIC,
    "POST /api/v1/auth/logout": P.SIGNED_IN,
    "POST /api/v1/auth/confirm": P.SIGNED_IN,
    "GET /api/v1/auth/me": P.SIGNED_IN,
    "GET /api/v1/auth/session": P.PUBLIC,
    "GET /api/v1/audit": P.READ_AUDIT,
    "GET /api/v1/settings": P.SIGNED_IN,
    "GET /api/v1/settings/{key}/history": P.SIGNED_IN,
    "PUT /api/v1/settings/personal/{key}": P.SIGNED_IN,
    "PUT /api/v1/settings/system/{key}": P.MANAGE_SYSTEM,
    "GET /api/v1/users": P.MANAGE_USERS,
    "POST /api/v1/users": P.MANAGE_USERS,
    "GET /api/v1/users/me": P.SIGNED_IN,
    "PUT /api/v1/users/me": P.SIGNED_IN,
    "PUT /api/v1/users/{user_id}/role": P.MANAGE_USERS,
    "POST /api/v1/users/{user_id}/disable": P.MANAGE_USERS,
    "POST /api/v1/users/{user_id}/reset-login": P.MANAGE_USERS,
    "GET /api/v1/instruments": P.VIEW,
    "POST /api/v1/instruments": P.RESEARCH,
    "GET /api/v1/instruments/{instrument_id}": P.VIEW,
    "GET /api/v1/instruments/{instrument_id}/chain": P.VIEW,
    "GET /api/v1/events": P.VIEW,
    "POST /api/v1/events": P.RESEARCH,
    "POST /api/v1/events/{event_id}/revisions": P.RESEARCH,
    "GET /api/v1/events/calendar": P.VIEW,
    "POST /api/v1/data/files": P.RESEARCH,
    "POST /api/v1/data/downloads": P.RESEARCH,
    "GET /api/v1/data/downloads": P.VIEW,
    "POST /api/v1/data/downloads/{download_id}/stop": P.RESEARCH,
    "POST /api/v1/data/downloads/{download_id}/resume": P.RESEARCH,
    "GET /api/v1/live": P.VIEW,
    "PUT /api/v1/live/{instrument_id}": P.TRADE,
    "DELETE /api/v1/live/{instrument_id}": P.TRADE,
    "GET /api/v1/live/{instrument_id}/bars": P.VIEW,
    "GET /api/v1/data/batches": P.VIEW,
    "GET /api/v1/data/bars": P.VIEW,
    "POST /api/v1/parameters/sets": P.RESEARCH,
    "GET /api/v1/parameters/sets": P.VIEW,
    "GET /api/v1/parameters/sets/{set_id}": P.VIEW,
    "POST /api/v1/parameters/formula/check": P.RESEARCH,
    "GET /api/v1/indicators": P.VIEW,
    "POST /api/v1/indicators/preview": P.RESEARCH,
    "POST /api/v1/indicators/formulas": P.RESEARCH,
    "POST /api/v1/indicators/python": P.MANAGE_SYSTEM,
    "POST /api/v1/analytics/volatility/quotes": P.RESEARCH,
    "GET /api/v1/analytics/volatility/{instrument_id}": P.VIEW,
    "POST /api/v1/analytics/options/open-interest": P.RESEARCH,
    "GET /api/v1/analytics/options/{instrument_id}": P.VIEW,
    "GET /api/v1/analytics/options/{instrument_id}/seasonality": P.VIEW,
    "GET /api/v1/analytics/options/{instrument_id}/rotation": P.VIEW,
    "POST /api/v1/scans": P.RESEARCH,
    "GET /api/v1/scans": P.VIEW,
    "GET /api/v1/scans/{scan_id}": P.VIEW,
    "POST /api/v1/scans/{scan_id}/run": P.RESEARCH,
    "GET /api/v1/brokers": P.VIEW,
    "PUT /api/v1/brokers/{account_id}": P.MANAGE_BROKERS,
    "DELETE /api/v1/brokers/{account_id}": P.MANAGE_BROKERS,
    "GET /api/v1/brokers/{account_id}/status": P.VIEW,
    "GET /api/v1/emergency": P.VIEW,
    "POST /api/v1/emergency/stop": P.TRADE,
    "POST /api/v1/emergency/close": P.MANAGE_BROKERS,
    "POST /api/v1/emergency/normal": P.MANAGE_BROKERS,
    "GET /api/v1/emergency/{account_id}/events": P.VIEW,
    "GET /api/v1/emergency/{account_id}/runbook": P.VIEW,
    "PUT /api/v1/emergency/{account_id}/runbook": P.MANAGE_BROKERS,
    "POST /api/v1/strategies/deployments": P.TRADE,
    "GET /api/v1/strategies/deployments": P.VIEW,
    "POST /api/v1/strategies/deployments/{deployment_id}/stage": P.TRADE,
    "GET /api/v1/orders": P.VIEW,
    "GET /api/v1/orders/{client_order_id}": P.VIEW,
    "POST /api/v1/orders/{client_order_id}/cancel": P.TRADE,
    "POST /api/v1/orders/{client_order_id}/approve": P.MANAGE_BROKERS,
    "POST /api/v1/orders/{client_order_id}/decline": P.TRADE,
    "GET /api/v1/orders/checks/{account_id}": P.VIEW,
    "GET /api/v1/portfolio": P.VIEW,
    "POST /api/v1/portfolio": P.TRADE,
    "GET /api/v1/portfolio/{account_id}": P.VIEW,
    "GET /api/v1/portfolio/{account_id}/ledger": P.VIEW,
    "POST /api/v1/portfolio/{account_id}/deposits": P.TRADE,
    "POST /api/v1/portfolio/{account_id}/corrections": P.MANAGE_BROKERS,
    "GET /api/v1/performance/{account_id}": P.VIEW,
    "GET /api/v1/performance/{account_id}/trades": P.VIEW,
    "POST /api/v1/backtests": P.RESEARCH,
    "GET /api/v1/backtests": P.VIEW,
    "GET /api/v1/backtests/{backtest_id}": P.VIEW,
    "POST /api/v1/backtests/{backtest_id}/stop": P.RESEARCH,
    "GET /api/v1/models": P.VIEW,
    "GET /api/v1/models/{model_id}": P.VIEW,
    "POST /api/v1/models/{model_id}/retire": P.RESEARCH,
    "POST /api/v1/models/runs": P.RESEARCH,
    "GET /api/v1/models/runs": P.VIEW,
    "GET /api/v1/models/runs/{run_id}": P.VIEW,
    "POST /api/v1/models/runs/{run_id}/stop": P.RESEARCH,
    "POST /api/v1/portfolio-plans": P.RESEARCH,
    "GET /api/v1/portfolio-plans": P.VIEW,
    "GET /api/v1/portfolio-plans/{plan_id}": P.VIEW,
    "POST /api/v1/optimizations": P.RESEARCH,
    "GET /api/v1/optimizations": P.VIEW,
    "GET /api/v1/optimizations/{search_id}": P.VIEW,
    "GET /api/v1/optimizations/{search_id}/heatmap": P.VIEW,
    "POST /api/v1/optimizations/{search_id}/stop": P.RESEARCH,
    "POST /api/v1/validations": P.RESEARCH,
    "GET /api/v1/validations": P.VIEW,
    "GET /api/v1/validations/trials/{version_id}": P.VIEW,
    "GET /api/v1/validations/final-period/{version_id}": P.VIEW,
    "GET /api/v1/validations/{check_id}": P.VIEW,
    "POST /api/v1/validations/{check_id}/final": P.RESEARCH,
    "POST /api/v1/validations/{check_id}/stop": P.RESEARCH,
    "POST /api/v1/strategies": P.RESEARCH,
    "POST /api/v1/strategies/check": P.RESEARCH,
    "POST /api/v1/strategies/python": P.MANAGE_SYSTEM,
    "GET /api/v1/strategies": P.VIEW,
    "GET /api/v1/strategies/measures": P.VIEW,
    "GET /api/v1/portfolio/{account_id}/proof": P.VIEW,
    "GET /api/v1/performance/{account_id}/days": P.VIEW,
    "GET /api/v1/analytics/volatility/{instrument_id}/history": P.VIEW,
    "GET /api/v1/analytics/options/{instrument_id}/history": P.VIEW,
    "GET /api/v1/strategies/versions/{version_id}": P.VIEW,
    "GET /api/v1/strategies/{strategy_id}/versions": P.VIEW,
    "GET /api/v1/strategies/versions/{version_id}/states": P.VIEW,
    "POST /api/v1/strategies/versions/{version_id}/states": P.TRADE,
    "GET /api/v1/risk/limits": P.VIEW,
    "GET /api/v1/risk/decisions": P.VIEW,
    "GET /api/v1/risk/usage/{account_id}": P.VIEW,
    "GET /api/v1/notifications": P.SIGNED_IN,
    "GET /api/v1/operations/health": P.MANAGE_SYSTEM,
    "GET /api/v1/operations/errors": P.MANAGE_SYSTEM,
    "GET /api/v1/operations/backups": P.MANAGE_SYSTEM,
    "POST /api/v1/operations/backups": P.MANAGE_SYSTEM,
    "POST /api/v1/notifications/{alert_id}/accept": P.SIGNED_IN,
    "POST /api/v1/notifications/test": P.SIGNED_IN,
}


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


def _is_socket(route: object) -> bool:
    return isinstance(getattr(route, "original_route", route), APIWebSocketRoute)


def routes(app: FastAPI) -> dict[str, object]:
    """Every address, also inside included routers and mounted applications."""
    return {
        f"{method} {route.path}": getattr(route.endpoint, "permission", None)
        for route in iter_route_contexts(app.routes)
        for method in (("WEBSOCKET",) if _is_socket(route) else route.methods or ("MOUNT",))
    }


async def test_the_table_lists_every_route_and_its_permission(app: FastAPI) -> None:
    assert routes(app) == EXPECTED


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


@pytest.mark.parametrize("name", sorted(name for name in EXPECTED if not name.startswith("WEBSOCKET")))
async def test_each_route_refuses_everyone_without_its_permission(
    clients: dict[Role | None, AsyncClient], name: str
) -> None:
    method, path = name.split(" ")
    path = re.sub(r"\{\w+_id\}", str(uuid4()), path.replace("{key}", "display.currency"))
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
