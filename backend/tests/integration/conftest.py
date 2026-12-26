"""Starts a temporary PostgreSQL and Redis with Docker Compose. Without Docker these tests fail."""

import os
import secrets
import subprocess
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import text

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import DatabaseSettings, RedisSettings
from quantdesk.core.database import Database

BACKEND = Path(__file__).resolve().parents[2]


class Services:
    """The two temporary stores. Ports are chosen by Docker, so they never clash with yours."""

    def __init__(self) -> None:
        self.password = secrets.token_hex(16)
        self._environment = os.environ | {
            "POSTGRES_PASSWORD": self.password,
            "POSTGRES_PORT": "0",
            "REDIS_PORT": "0",
        }
        self._base = ["docker", "compose", "--project-name", f"quantdesk-test-{os.getpid()}"]
        self._base += ["--file", str(BACKEND.parent / "infra/docker-compose.yml")]

    def compose(self, *arguments: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed command, no outside input
            [*self._base, *arguments], env=self._environment, capture_output=True, text=True, timeout=180
        )
        if done.returncode:
            raise RuntimeError(f"docker compose {arguments[0]} failed: {done.stderr[-2000:]}")
        return done.stdout.strip()

    def port(self, service: str, inside: int) -> int:
        return int(self.compose("port", service, str(inside)).rsplit(":", 1)[1])

    def database(self) -> DatabaseSettings:
        return DatabaseSettings.model_validate(
            {
                "host": "127.0.0.1",
                "port": self.port("postgres", 5432),
                "name": "quantdesk",
                "user": "quantdesk",
                "password": self.password,
            }
        )

    def redis(self) -> RedisSettings:
        return RedisSettings(host="127.0.0.1", port=self.port("redis", 6379))


@pytest.fixture(scope="session")
def services() -> Iterator[Services]:
    stores = Services()
    try:
        stores.compose("up", "--detach", "--wait", "postgres", "redis")
        yield stores
    finally:
        stores.compose("down", "--volumes")


@pytest.fixture(scope="session")
def database_settings(services: Services) -> DatabaseSettings:
    return services.database()


@pytest.fixture(scope="session")
def redis_settings(services: Services) -> RedisSettings:
    return services.redis()


@pytest.fixture(scope="session")
def alembic_config(database_settings: DatabaseSettings) -> Config:
    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["database"] = database_settings
    return config


@pytest.fixture
async def database(database_settings: DatabaseSettings, alembic_config: Config) -> AsyncIterator[Database]:
    """An empty database at the newest version."""
    command.upgrade(alembic_config, "head")
    store = Database(database_settings)
    async with store.transaction() as session:
        await session.execute(text("truncate outbox, processed_events restart identity"))
        await session.execute(text("drop table if exists effects"))
        await session.execute(text("create table effects (event_id uuid)"))
    yield store
    async with store.transaction() as session:
        await session.execute(text("drop table effects"))
    await store.close()


@pytest.fixture
async def redis(redis_settings: RedisSettings) -> AsyncIterator[Redis]:
    client = Redis(host=redis_settings.host, port=redis_settings.port, decode_responses=True)
    await client.flushall()
    yield client
    await client.aclose()


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(datetime(2025, 1, 2, 14, 30, tzinfo=UTC))
