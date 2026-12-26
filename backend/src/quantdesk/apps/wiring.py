"""The only place where adapters are chosen and connected."""

from dataclasses import dataclass
from uuid import UUID

from pydantic import SecretStr
from redis.asyncio import Redis

from quantdesk.access.audit_trail import AuditTrail
from quantdesk.access.crypto import SecretBox
from quantdesk.access.models import AccountStatus, Role
from quantdesk.access.service import AccessService, SecretStore
from quantdesk.core.bus import EventBus
from quantdesk.core.clock import Clock, SystemClock
from quantdesk.core.config import RedisSettings, Settings
from quantdesk.core.database import Database
from quantdesk.core.domain import TradingCalendar
from quantdesk.core.logging import register_secret
from quantdesk.core.redis_bus import RedisBus
from quantdesk.history.service import HistoryService
from quantdesk.history.store import HistoryStore
from quantdesk.instruments.service import InstrumentService
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.market_events.service import MarketEventService
from quantdesk.notifications.channels import build_channels
from quantdesk.notifications.service import NotificationService, Recipients
from quantdesk.operations.health import HealthChecks
from quantdesk.operations.service import OperationsService
from quantdesk.parameters.service import ParameterService
from quantdesk.settings.service import SettingsService
from quantdesk.users.service import UserService

_REDIS_SECONDS = 5


@dataclass(frozen=True)
class Container:
    settings: Settings
    clock: Clock
    database: Database
    redis: Redis
    bus: EventBus
    user_settings: SettingsService
    access: AccessService
    secrets: SecretStore
    audit: AuditTrail
    users: UserService
    instruments: InstrumentService
    calendar: TradingCalendar
    market_events: MarketEventService
    history: HistoryService
    parameters: ParameterService
    notifications: NotificationService
    operations: OperationsService

    async def close(self) -> None:
        await self.redis.aclose()
        await self.database.close()


def _register_secrets(settings: Settings) -> None:
    """Every secret in the settings is removed from the logs, whatever its section."""
    for section in (getattr(settings, name) for name in type(settings).model_fields):
        for value in (getattr(section, name) for name in type(section).model_fields):
            if isinstance(value, SecretStr):
                register_secret(value.get_secret_value())


def _connect_redis(settings: RedisSettings) -> Redis:
    return Redis(
        host=settings.host,
        port=settings.port,
        decode_responses=True,
        socket_timeout=_REDIS_SECONDS,
        socket_connect_timeout=_REDIS_SECONDS,
    )


def _owners(access: AccessService) -> Recipients:
    """System alerts go to the owner."""

    async def owners() -> list[UUID]:
        people = await access.accounts()
        return [a.user_id for a in people if a.role is Role.OWNER and a.status is AccountStatus.ACTIVE]

    return owners


def build_container(settings: Settings, clock: Clock | None = None) -> Container:
    _register_secrets(settings)
    clock = clock or SystemClock()
    redis = _connect_redis(settings.redis)
    database = Database(settings.database)
    box = SecretBox(settings.security.master_key.get_secret_value())
    access = AccessService(database, clock, box, settings.security)
    user_settings = SettingsService(database, clock)
    notifications = NotificationService(
        database, clock, user_settings, build_channels(settings.notifications), _owners(access)
    )
    bus = RedisBus(redis)
    instruments, calendar = InstrumentService(database), UsCalendar()
    store = HistoryStore(settings.history.directory)
    health = HealthChecks(database, redis, bus, clock, settings.operations)
    return Container(
        settings=settings,
        clock=clock,
        database=database,
        redis=redis,
        bus=bus,
        user_settings=user_settings,
        access=access,
        secrets=SecretStore(database, clock, box),
        audit=AuditTrail(database, clock),
        users=UserService(database, access, settings.security.max_people),
        instruments=instruments,
        calendar=calendar,
        market_events=MarketEventService(database, clock, instruments),
        history=HistoryService(database, clock, instruments, calendar, store),
        parameters=ParameterService(database, clock),
        notifications=notifications,
        operations=OperationsService(database, clock, bus, notifications, health),
    )
