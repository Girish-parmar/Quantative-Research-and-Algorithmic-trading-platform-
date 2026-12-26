"""The only place where adapters are chosen and connected."""

from dataclasses import dataclass
from uuid import UUID

from httpx import AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis

from quantdesk.access.audit_trail import AuditTrail
from quantdesk.access.crypto import SecretBox
from quantdesk.access.errors import SecretUnreadableError
from quantdesk.access.models import AccountStatus, Role
from quantdesk.access.service import AccessService, SecretStore
from quantdesk.core.bus import EventBus
from quantdesk.core.clock import Clock, SystemClock
from quantdesk.core.config import RedisSettings, Settings
from quantdesk.core.database import Database
from quantdesk.core.domain import TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.logging import register_secret
from quantdesk.core.redis_bus import RedisBus
from quantdesk.history.providers.alpaca import AlpacaHistory, Keys
from quantdesk.history.service import Downloads, HistoryService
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
ALPACA_KEY, ALPACA_SECRET = "alpaca.paper.key", "alpaca.paper.secret"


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
    downloads: Downloads
    http: AsyncClient
    parameters: ParameterService
    notifications: NotificationService
    operations: OperationsService

    async def close(self) -> None:
        await self.http.aclose()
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


def _alpaca_keys(secrets: SecretStore) -> Keys:
    """The owner saves them in the app (T064). They are read each time, so a new key works at once."""

    async def keys() -> tuple[str, str]:
        try:
            return await secrets.read(ALPACA_KEY), await secrets.read(ALPACA_SECRET)
        except SecretUnreadableError as error:
            raise BrokerError(
                "There are no Alpaca keys yet.",
                action="Add the keys of your paper account first.",
                code=ErrorCode.BROKER_LOGIN_NEEDED,
            ) from error

    return keys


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
    history = HistoryService(database, clock, instruments, calendar, store)
    secrets, http = SecretStore(database, clock, box), AsyncClient()
    # Interactive Brokers joins in T065, when there is a connection to IB Gateway.
    sources = {"alpaca": AlpacaHistory(http, _alpaca_keys(secrets), calendar, clock)}
    health = HealthChecks(database, redis, bus, clock, settings.operations)
    return Container(
        settings=settings,
        clock=clock,
        database=database,
        redis=redis,
        bus=bus,
        user_settings=user_settings,
        access=access,
        secrets=secrets,
        audit=AuditTrail(database, clock),
        users=UserService(database, access, settings.security.max_people),
        instruments=instruments,
        calendar=calendar,
        market_events=MarketEventService(database, clock, instruments),
        history=history,
        downloads=Downloads(database, clock, instruments, history, sources),
        http=http,
        parameters=ParameterService(database, clock),
        notifications=notifications,
        operations=OperationsService(database, clock, bus, notifications, health),
    )
