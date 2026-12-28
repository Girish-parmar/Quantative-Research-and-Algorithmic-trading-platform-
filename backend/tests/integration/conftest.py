"""Starts a temporary PostgreSQL and Redis with Docker Compose. Without Docker these tests fail."""

import base64
import os
import secrets
import subprocess
import tomllib
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from integration_helpers import LIMIT, ORIGIN
from redis.asyncio import Redis
from sqlalchemy import create_engine, text

from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import DatabaseSettings, RedisSettings, Settings
from quantdesk.core.database import Database, database_url, metadata

BACKEND = Path(__file__).resolve().parents[2]


class Services:
    """The two temporary stores. Ports are chosen by Docker, so they never clash with yours."""

    def __init__(self) -> None:
        self.password = secrets.token_hex(16)
        self.app_password = secrets.token_hex(16)
        self._environment = os.environ | {
            "POSTGRES_PASSWORD": self.password,
            "APP_DB_PASSWORD": self.app_password,
            "MASTER_KEY": "unused-by-the-stores",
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
                "user": "quantdesk_app",
                "password": self.app_password,
                "admin_user": "quantdesk",
                "admin_password": self.password,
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
    names = ", ".join(table.name for table in metadata.sorted_tables)
    owner = create_engine(database_url(database_settings, admin=True))
    with owner.begin() as connection:
        connection.execute(text(f"truncate {names} restart identity"))
        connection.execute(text("drop table if exists effects"))
        connection.execute(text("create table effects (event_id uuid)"))
        connection.execute(text("grant select, insert on effects to quantdesk_app"))
    store = Database(database_settings)
    yield store
    await store.close()
    owner.dispose()  # a test may have put another database in its place
    with owner.begin() as connection:
        connection.execute(text("drop table if exists effects"))
    owner.dispose()


@pytest.fixture
async def redis(redis_settings: RedisSettings) -> AsyncIterator[Redis]:
    client = Redis(host=redis_settings.host, port=redis_settings.port, decode_responses=True)
    await client.flushall()
    yield client
    await client.aclose()


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(datetime(2025, 1, 2, 14, 30, tzinfo=UTC))


def load_limits() -> dict[str, object]:
    """The owner's real limits."""
    limits = tomllib.loads((BACKEND.parent / "config/risk_limits.toml").read_text(), parse_float=Decimal)
    gates = tomllib.loads((BACKEND.parent / "config/gates.toml").read_text(), parse_float=Decimal)
    return {"order_limits": limits.pop("order"), "risk_limits": limits, "gates": gates}


@pytest.fixture
def settings(database_settings: DatabaseSettings, redis_settings: RedisSettings, tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {
            "trading": {"mode": "paper", "live_enabled": False},
            "database": database_settings,
            "redis": redis_settings,
            "api": {
                "host": "127.0.0.1",
                "port": 8000,
                "max_request_bytes": 1000,
                "requests_per_minute": LIMIT,
                "allowed_origins": (ORIGIN,),
            },
            "logging": {"level": "INFO"},
            "security": {
                "master_key": base64.b64encode(secrets.token_bytes(32)).decode(),
                "session_idle_minutes": 30,
                "session_hours": 12,
                "confirm_minutes": 10,
                "logins_per_minute": 60,
                "max_people": 4,
            },
            "notifications": {"email_host": "", "email_port": 587, "email_user": "", "email_from": ""},
            "operations": {"backup_directory": tmp_path, "backups_kept": 2, "min_free_disk": 0.01},
            "history": {"directory": tmp_path / "history"},
            "brokers": {
                "directory": tmp_path / "brokers",
                "alpaca": "https://paper-api.alpaca.markets",
                "ibkr": "127.0.0.1:4002",
            },
            "live_prices": {"source": "alpaca", "stock_feed": "iex", "option_feed": "indicative"},
            "emergency": {"directory": tmp_path / "emergency"},
            **load_limits(),
        }
    )


@pytest.fixture
async def container(
    settings: Settings, database: Database, clock: SimulatedClock
) -> AsyncIterator[Container]:
    """Uses the empty database that the `database` fixture prepared."""
    built = build_container(settings, clock)
    yield built
    await built.close()
