"""The only place where adapters are chosen and connected."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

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
from quantdesk.core.config import OrderLimits, RedisSettings, Settings
from quantdesk.core.database import Database
from quantdesk.core.domain import Bar, Side, Timeframe, TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.logging import register_secret
from quantdesk.core.redis_bus import RedisBus
from quantdesk.costs.service import CostService
from quantdesk.features.service import FeatureService
from quantdesk.history.ports import HistorySource
from quantdesk.history.providers.alpaca import AlpacaHistory, Keys
from quantdesk.history.service import Downloads, HistoryService
from quantdesk.history.store import HistoryStore
from quantdesk.indicators.sandbox import Sandbox
from quantdesk.indicators.service import IndicatorService
from quantdesk.instruments.models import Kind
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.instruments.service import InstrumentService
from quantdesk.livedata.ports import PriceSource
from quantdesk.livedata.service import LiveDataService
from quantdesk.market_events.models import EventKind
from quantdesk.market_events.ports import EventReader
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.market_events.service import MarketEventService
from quantdesk.notifications.channels import build_channels
from quantdesk.notifications.service import NotificationService, Recipients
from quantdesk.operations.health import HealthChecks
from quantdesk.operations.service import OperationsService
from quantdesk.options_analytics.service import OptionsAnalyticsService
from quantdesk.parameters.service import ParameterService
from quantdesk.settings.service import SettingsService
from quantdesk.slippage.errors import IlliquidError
from quantdesk.slippage.liquidity import Limits, check_liquidity
from quantdesk.slippage.models import Market
from quantdesk.slippage.service import SlippageService
from quantdesk.users.service import UserService
from quantdesk.volatility.service import VolatilityService

_REDIS_SECONDS = 5
_NEW_YORK = ZoneInfo("America/New_York")
_QUARTER = timedelta(days=100)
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
    max_price_age: timedelta
    livedata: LiveDataService
    costs: CostService
    slippage: SlippageService
    price_source: PriceSource | None
    """None until a broker is connected (T064, T065). Until then every price is missing."""
    http: AsyncClient
    parameters: ParameterService
    indicators: IndicatorService
    volatility: VolatilityService
    features: FeatureService
    options_analytics: OptionsAnalyticsService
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


class RecentMinutes:
    """Lets live prices fill a gap from a source of past prices."""

    def __init__(self, source: HistorySource, instruments: InstrumentReader, clock: Clock) -> None:
        self._source = source
        self._instruments = instruments
        self._clock = clock

    async def minutes(self, instrument_id: UUID, start: datetime, end: datetime) -> list[Bar] | None:
        now = self._clock.now()
        if end > self._source.newest(now):
            return None
        item = await self._instruments.get(instrument_id, now)
        symbol = await self._instruments.to_symbol(instrument_id, self._source.symbols, now)
        fetched = await self._source.fetch(symbol, item.kind, Timeframe.M1, start, end)
        return [bar.checked(instrument_id) for bar in fetched.bars]


class KnownEvents:
    """Lets the analytics see splits and earnings."""

    def __init__(self, events: EventReader, instruments: InstrumentReader) -> None:
        self._events = events
        self._instruments = instruments

    async def splits(
        self, instrument_id: UUID, start: datetime, end: datetime, *, as_of: datetime
    ) -> list[date]:
        found = await self._events.between(instrument_id, start, end, as_of=as_of)
        return [e.starts_at.astimezone(_NEW_YORK).date() for e in found if e.kind is EventKind.SPLIT]

    async def had_earnings(
        self, instrument_id: UUID, start: datetime, end: datetime, *, as_of: datetime
    ) -> bool | None:
        """Companies report every quarter. If none is known for that long, a date is missing."""
        if (await self._instruments.get(instrument_id, as_of)).kind is not Kind.SHARE:
            return False
        found = await self._events.between(instrument_id, start - _QUARTER, end, as_of=as_of)
        dates = [event.starts_at for event in found if event.kind is EventKind.EARNINGS]
        return any(start < moment <= end for moment in dates) if dates else None


class EntrySize:
    """Lets the analytics ask the owner's liquidity rules.

    Daily prices have no bid and ask, so the close stands for both. The order check looks at the real quote.
    """

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = Limits(limits.max_share_of_daily_volume, limits.max_option_spread)

    def refusal(
        self, kind: Kind, amount: Decimal, price: Decimal, daily_volume: Decimal, daily_volatility: Decimal
    ) -> str | None:
        try:
            market = Market(price, price, daily_volume, daily_volatility)
            check_liquidity(kind, Side.BUY, amount / price, market, self._limits)
        except IlliquidError as error:
            return str(error)
        return None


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
    market_events = MarketEventService(database, clock, instruments)
    company_events = KnownEvents(market_events, instruments)
    volatility = VolatilityService(database, clock, calendar, instruments, history, company_events)
    indicators = IndicatorService(database, clock, Sandbox())
    secrets, http = SecretStore(database, clock, box), AsyncClient()
    # Interactive Brokers joins in T065, when there is a connection to IB Gateway.
    alpaca = AlpacaHistory(http, _alpaca_keys(secrets), calendar, clock)
    max_price_age = timedelta(seconds=settings.order_limits.max_price_age_seconds)
    minutes = RecentMinutes(alpaca, instruments, clock)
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
        market_events=market_events,
        history=history,
        downloads=Downloads(database, clock, instruments, history, {"alpaca": alpaca}),
        max_price_age=max_price_age,
        livedata=LiveDataService(database, clock, calendar, max_price_age, minutes),
        costs=CostService.load(),
        slippage=SlippageService(database, instruments, settings.order_limits),
        price_source=None,
        http=http,
        parameters=ParameterService(database, clock),
        volatility=volatility,
        indicators=indicators,
        options_analytics=OptionsAnalyticsService(
            database,
            clock,
            calendar,
            instruments,
            history,
            volatility,
            company_events,
            market_events,
            EntrySize(settings.order_limits),
        ),
        features=FeatureService(database, clock, calendar, history, indicators, volatility, market_events),
        notifications=notifications,
        operations=OperationsService(database, clock, bus, notifications, health),
    )
