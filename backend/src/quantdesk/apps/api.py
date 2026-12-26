"""Web API process. Start it with: python -m quantdesk.apps.api"""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any, cast

import uvicorn
from fastapi import FastAPI
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

import quantdesk
from quantdesk.apps.middleware import install_middleware
from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.config import settings_from_environment
from quantdesk.core.errors import ErrorCode, SystemProblem
from quantdesk.core.logging import configure_logging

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


def create_app(container: Container) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await container.close()

    app = FastAPI(title="QuantDesk", openapi_url=None, lifespan=lifespan)
    install_middleware(app, container.settings.api, container.clock)

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        """Public, so it says nothing about the cause."""
        await _check_stores(container)
        return {"status": "ok"}

    return app


def main() -> None:
    settings = settings_from_environment(os.environ)
    configure_logging(settings.logging.level, code_version=quantdesk.__version__, mode=settings.trading.mode)
    uvicorn.run(
        create_app(build_container(settings)),
        host=settings.api.host,
        port=settings.api.port,
        log_config=None,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
