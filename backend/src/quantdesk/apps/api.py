"""Web API process. Start it with: python -m quantdesk.apps.api"""

import argparse
import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID

import uvicorn
from fastapi import Depends, FastAPI
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

import quantdesk
from quantdesk.access.api import access_router
from quantdesk.access.errors import PersonRuleError
from quantdesk.access.models import Role
from quantdesk.apps.middleware import install_middleware, permission_check
from quantdesk.apps.scheduler import common_jobs, run_jobs
from quantdesk.apps.wiring import Container, build_container
from quantdesk.backtest.api import backtests_router
from quantdesk.brokers.api import brokers_router
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Permission, requires
from quantdesk.core.errors import ErrorCode, SystemProblem
from quantdesk.core.logging import configure_logging
from quantdesk.emergency.api import emergency_router
from quantdesk.history.api import history_router
from quantdesk.indicators.api import indicators_router
from quantdesk.instruments.api import instruments_router
from quantdesk.livedata.api import live_router
from quantdesk.market_events.api import events_router
from quantdesk.ml.api import models_router
from quantdesk.notifications.api import notifications_router
from quantdesk.operations.api import operations_router
from quantdesk.optimize.api import optimizations_router
from quantdesk.options_analytics.api import options_router
from quantdesk.orders.api import orders_router
from quantdesk.parameters.api import parameters_router
from quantdesk.performance.api import performance_router
from quantdesk.portfolio.api import portfolio_router
from quantdesk.portfolio_opt.api import plans_router
from quantdesk.risk.api import risk_router
from quantdesk.scanner.api import scanner_router
from quantdesk.settings.api import settings_router
from quantdesk.strategies.api import strategies_router
from quantdesk.users.api import users_router
from quantdesk.validation.api import validations_router
from quantdesk.volatility.api import volatility_router

_HEALTH_SECONDS = 2


async def _check_stores(container: Container) -> None:
    try:
        async with asyncio.timeout(_HEALTH_SECONDS):
            await container.database.check()
            await cast(Awaitable[Any], container.redis.ping())
    except (SQLAlchemyError, RedisError, OSError) as error:
        raise SystemProblem(
            "not ok", action="Look at the system health page or the log.", code=ErrorCode.SYSTEM_UNAVAILABLE
        ) from error


def _connected(container: Container) -> Callable[[], Awaitable[list[UUID]]]:
    async def accounts() -> list[UUID]:
        return [item.account_id for item in await container.brokers.connections()]

    return accounts


def create_app(container: Container) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with run_jobs(common_jobs(container, "api")):
                yield
        finally:
            await container.close()

    guard = Depends(permission_check(container.access))
    app = FastAPI(title="QuantDesk", openapi_url=None, lifespan=lifespan, dependencies=[guard])
    install_middleware(app, container)

    @app.get("/api/v1/health")
    @requires(Permission.PUBLIC)
    async def health() -> dict[str, str]:
        """Public, so it says nothing about the cause."""
        await _check_stores(container)
        return {"status": "ok"}

    app.include_router(access_router(container.access, container.audit))
    app.include_router(settings_router(container.user_settings))
    app.include_router(users_router(container.users))
    app.include_router(instruments_router(container.instruments, container.clock))
    app.include_router(events_router(container.market_events, container.calendar, container.clock))
    app.include_router(
        history_router(container.history, container.downloads, container.calendar, container.clock)
    )
    app.include_router(live_router(container.livedata, container.instruments, container.clock))
    app.include_router(parameters_router(container.parameters))
    app.include_router(indicators_router(container.indicators))
    app.include_router(volatility_router(container.volatility, container.clock))
    app.include_router(options_router(container.options_analytics, container.clock))
    app.include_router(scanner_router(container.scanner))
    app.include_router(strategies_router(container.strategies))
    app.include_router(backtests_router(container.backtests))
    app.include_router(validations_router(container.validations))
    app.include_router(optimizations_router(container.optimizations))
    app.include_router(models_router(container.models))
    app.include_router(plans_router(container.plans))
    app.include_router(brokers_router(container.brokers))
    app.include_router(orders_router(container.orders))
    app.include_router(emergency_router(container.emergency, _connected(container)))
    app.include_router(portfolio_router(container.portfolio, container.clock))
    app.include_router(performance_router(container.performance))
    settings = container.settings
    app.include_router(risk_router(container.risk, settings.order_limits, settings.risk_limits))
    app.include_router(notifications_router(container.notifications))
    app.include_router(operations_router(container.operations))
    return app


async def run_command(container: Container, command: str, name: str) -> None:
    """Make the first owner, or replace a lost phone or password. Needs access to this computer."""
    if command == "create-owner":
        invitation = await container.access.invite(name, Role.OWNER)
    else:
        found = [a.user_id for a in await container.access.accounts() if a.name.lower() == name.lower()]
        if not found:
            raise PersonRuleError("This person does not exist.")
        invitation = await container.access.reset_login(found[0])
    await container.audit.record(f"command line: {command}", "done", user_id=invitation.user_id, address=None)
    print(f"Token: {invitation.token} (use it once within 24 hours, and share it with nobody else)")


async def _run_and_close(container: Container, command: str, name: str) -> None:
    try:
        await run_command(container, command, name)
    finally:
        await container.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m quantdesk.apps.api", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    for command in ("create-owner", "reset-login"):
        commands.add_parser(command).add_argument("name")
    arguments = parser.parse_args()
    settings = settings_from_environment(os.environ)
    configure_logging(settings.logging.level, code_version=quantdesk.__version__, mode=settings.trading.mode)
    container = build_container(settings)
    if arguments.command:
        asyncio.run(_run_and_close(container, arguments.command, arguments.name))
        return
    logging.getLogger().addHandler(container.operations.collector)
    uvicorn.run(
        create_app(container),
        host=settings.api.host,
        port=settings.api.port,
        log_config=None,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
