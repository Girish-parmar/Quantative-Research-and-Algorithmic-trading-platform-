"""The only place where adapters are chosen and connected."""

from dataclasses import dataclass

from redis.asyncio import Redis

from quantdesk.core.bus import EventBus
from quantdesk.core.clock import Clock, SystemClock
from quantdesk.core.config import RedisSettings, Settings
from quantdesk.core.database import Database
from quantdesk.core.logging import register_secret
from quantdesk.core.redis_bus import RedisBus

_REDIS_SECONDS = 5


@dataclass(frozen=True)
class Container:
    settings: Settings
    clock: Clock
    database: Database
    redis: Redis
    bus: EventBus

    async def close(self) -> None:
        await self.redis.aclose()
        await self.database.close()


def _connect_redis(settings: RedisSettings) -> Redis:
    return Redis(
        host=settings.host,
        port=settings.port,
        decode_responses=True,
        socket_timeout=_REDIS_SECONDS,
        socket_connect_timeout=_REDIS_SECONDS,
    )


def build_container(settings: Settings) -> Container:
    register_secret(settings.database.password.get_secret_value())
    redis = _connect_redis(settings.redis)
    return Container(
        settings=settings,
        clock=SystemClock(),
        database=Database(settings.database),
        redis=redis,
        bus=RedisBus(redis),
    )
