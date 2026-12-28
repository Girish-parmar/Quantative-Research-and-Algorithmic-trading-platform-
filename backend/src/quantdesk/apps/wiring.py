"""The only place where adapters are chosen and connected."""

import asyncio
import hashlib
import json
import logging
import random
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import partial
from itertools import cycle, pairwise
from math import exp, isfinite, log
from pathlib import Path
from typing import ClassVar, Literal, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import numpy as np
from httpx import AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.exc import SQLAlchemyError

import quantdesk
from quantdesk.access.audit_trail import AuditTrail
from quantdesk.access.crypto import SecretBox
from quantdesk.access.models import AccountStatus, Role
from quantdesk.access.service import AccessService, SecretStore
from quantdesk.backtest.models import in_new_york
from quantdesk.backtest.repository import SavedBacktests
from quantdesk.backtest.service import BacktestParts, BacktestService, is_real_test
from quantdesk.brokers.adapters.alpaca import AlpacaBroker, read_keys
from quantdesk.brokers.adapters.ibkr import (
    Contracts,
    IbkrBroker,
    IbkrGateway,
    Learn,
    forget,
)
from quantdesk.brokers.adapters.simulated import InFile, ShownPrice, SimulatedBroker
from quantdesk.brokers.errors import ConnectionSettingsError
from quantdesk.brokers.models import BrokerName
from quantdesk.brokers.ports import BrokerPort, InstrumentBook
from quantdesk.brokers.repository import BrokerRepository
from quantdesk.brokers.service import BrokerService, Builder, Login, Names, label
from quantdesk.core.bus import EventBus
from quantdesk.core.clock import Clock, SystemClock
from quantdesk.core.config import OrderLimits, RedisSettings, Settings
from quantdesk.core.database import Database
from quantdesk.core.domain import Bar, Mode, OrderIntent, Quote, Session, Side, Timeframe, TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.core.logging import register_secret
from quantdesk.core.redis_bus import RedisBus
from quantdesk.costs.service import CostService
from quantdesk.emergency.repository import Files
from quantdesk.emergency.service import EmergencyService
from quantdesk.execution.engine import Engine, EngineParts
from quantdesk.execution.models import Held, Span, Trades
from quantdesk.execution.service import OrderPlanner
from quantdesk.features.service import FeatureService
from quantdesk.history.errors import NoHistoryError
from quantdesk.history.models import Adjustment, Columns, Incoming, Series
from quantdesk.history.ports import HistorySource
from quantdesk.history.providers.alpaca import AlpacaHistory
from quantdesk.history.providers.ibkr import IbkrHistory
from quantdesk.history.providers.synthetic import SAMPLES, SampleHistory
from quantdesk.history.service import Downloads, HistoryService
from quantdesk.history.store import HistoryStore
from quantdesk.indicators.models import Bars
from quantdesk.indicators.sandbox import Sandbox
from quantdesk.indicators.service import IndicatorService
from quantdesk.instruments.errors import InstrumentError, InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right, Source
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.instruments.service import InstrumentService
from quantdesk.livedata.aggregator import LIVE_TIMEFRAMES
from quantdesk.livedata.models import LivePrice, PriceStatus
from quantdesk.livedata.ports import PriceSource
from quantdesk.livedata.providers.alpaca import AlpacaPrices, OptionPrice
from quantdesk.livedata.providers.ibkr import IbkrPrices
from quantdesk.livedata.providers.replay import SamplePrices
from quantdesk.livedata.service import LiveDataService
from quantdesk.market_events.models import EventKind
from quantdesk.market_events.ports import EventReader
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.market_events.service import MarketEventService
from quantdesk.ml.drift import ModelWatch
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.ports import ModelStore
from quantdesk.ml.repository import SavedRuns
from quantdesk.ml.rl_env import Fee
from quantdesk.ml.service import ModelParts, ModelService
from quantdesk.ml.serving import ModelSignals
from quantdesk.notifications.channels import build_channels
from quantdesk.notifications.models import Notice, Severity
from quantdesk.notifications.service import NotificationService, Recipients
from quantdesk.operations.health import HealthChecks
from quantdesk.operations.service import OperationsService
from quantdesk.optimize.repository import SavedOptimizations
from quantdesk.optimize.service import OptimizeParts, OptimizeService
from quantdesk.options_analytics.models import ContractDay, OpenInterestDay
from quantdesk.options_analytics.service import OptionsAnalyticsService
from quantdesk.orders.repository import SavedOrders
from quantdesk.orders.service import OrderParts, OrderService
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.models import ParameterType, ParameterValue, Space
from quantdesk.parameters.service import ParameterService
from quantdesk.performance.models import Trade
from quantdesk.performance.service import PerformanceService
from quantdesk.performance.trades import Finder
from quantdesk.portfolio.models import Mark
from quantdesk.portfolio.ports import PortfolioReader
from quantdesk.portfolio.service import PortfolioService
from quantdesk.portfolio_opt.errors import PortfolioPlanError
from quantdesk.portfolio_opt.models import ItemKind, Material, Wish
from quantdesk.portfolio_opt.repository import SavedPlans
from quantdesk.portfolio_opt.service import PlanService, owners_limits
from quantdesk.risk.models import Facts, units_of
from quantdesk.risk.repository import SavedDecisions
from quantdesk.risk.service import RiskEngine, RiskService
from quantdesk.scanner.conditions import MeasureValue, View
from quantdesk.scanner.service import ScannerService
from quantdesk.settings.service import SettingsService
from quantdesk.sizing.service import SizingService
from quantdesk.slippage.errors import IlliquidError
from quantdesk.slippage.liquidity import Limits, check_liquidity
from quantdesk.slippage.models import START_K, Market, SquareRootImpact, expected_price, room_for
from quantdesk.slippage.service import SlippageService
from quantdesk.strategies.compiler import Compiler
from quantdesk.strategies.evaluator import Evaluator
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Emergency, OptionQuote, Run
from quantdesk.strategies.repository import SavedActions
from quantdesk.strategies.schema import Document
from quantdesk.strategies.service import StrategyRunner, StrategyService
from quantdesk.users.service import UserService
from quantdesk.validation.holdout import FinalTests
from quantdesk.validation.models import Subject
from quantdesk.validation.repository import SavedFinals, SavedTrials, SavedValidations
from quantdesk.validation.service import ValidationParts, ValidationService
from quantdesk.validation.trials import TrialBook, returns_of
from quantdesk.volatility import models as option_days
from quantdesk.volatility.models import Measure, Quality, QuoteDay
from quantdesk.volatility.pricing import Terms, american_price
from quantdesk.volatility.service import VolatilityService

_LOGGER = logging.getLogger(__name__)
_REDIS_SECONDS = 5
_VOLUME_DAYS = timedelta(days=30)
_SHORT_BARS = frozenset({Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.M30})
_NEW_YORK = ZoneInfo("America/New_York")
_QUARTER = timedelta(days=100)
_FIRST_DAY = datetime(2000, 1, 1, tzinfo=_NEW_YORK)
"""The calendar of trading days begins here."""
_MOST_CASH = 100_000_000
"""Of a simulated account (my choice)."""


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
        password=settings.password.get_secret_value() if settings.password else None,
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


class BrokerLogin:
    """The login of the connected paper account also gives prices. It is read each time."""

    def __init__(self, database: Database, secrets: SecretStore, broker: BrokerName) -> None:
        self._database = database
        self._secrets = secrets
        self._broker = broker

    async def account(self) -> UUID | None:
        async with self._database.transaction() as session:
            found = await BrokerRepository(session).all()
        return next((c.account_id for c in found if c.broker is self._broker and not c.locked), None)

    async def read(self) -> Mapping[str, str]:
        account_id = await self.account()
        if account_id is None:
            raise BrokerError(
                f"There are no keys and no login for {self._broker} yet.",
                action="Connect your paper account first.",
                code=ErrorCode.BROKER_LOGIN_NEEDED,
            )
        return _known_secrets(json.loads(await self._secrets.read(label(account_id))))

    async def keys(self) -> tuple[str, str]:
        return read_keys(await self.read())


def _known_secrets(login: Mapping[str, str]) -> Mapping[str, str]:
    """No part of a login may appear in the logs."""
    for value in login.values():
        register_secret(value)
    return login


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


SAMPLE = "sample"
"""The source of made-up prices. The screens say so on every page."""


class Samples:
    """Keeps a small made-up market ready, so that everything can be tried without an account."""

    _SINCE = datetime(2020, 1, 1, tzinfo=UTC)
    _DAYS: ClassVar[dict[Timeframe, timedelta | None]] = {
        Timeframe.D1: None,
        Timeframe.M1: timedelta(days=90),
    }
    _USUAL = timedelta(days=1100)
    """Three years of the other bars. One year of them is kept for final tests (my choice)."""

    def __init__(
        self,
        source: SampleHistory,
        instruments: InstrumentService,
        history: HistoryService,
        livedata: LiveDataService,
        calendar: TradingCalendar,
        clock: Clock,
    ) -> None:
        self._source = source
        self._instruments = instruments
        self._history = history
        self._livedata = livedata
        self._calendar = calendar
        self._clock = clock

    async def minutes(self, instrument_id: UUID, start: datetime, end: datetime) -> list[Bar] | None:
        """It also gives the minute that is still running. Only the made-up live prices may use it."""
        item = await self._instruments.get(instrument_id, self._clock.now())
        if item.symbol not in SAMPLES:
            return []
        found = await self._source.fetch(item.symbol, item.kind, Timeframe.M1, start, end)
        return [bar.checked(instrument_id) for bar in found.bars]

    async def update(self) -> None:
        """Adds what is missing. A stop does no harm: the next run goes on."""
        now = self._clock.now()
        finished = [
            s.closes for s in self._calendar.sessions(now - timedelta(days=10), now) if s.closes <= now
        ]
        items = [await self._item(symbol, now) for symbol in SAMPLES]
        saved = {
            (item.id, batch.series.timeframe): batch.end  # the newest one comes first
            for item in items
            for batch in reversed(await self._history.batches(item.id))
            if batch.series.source == SAMPLE and batch.accepted
        }
        # The days first: they are quick, and most things need only them. The minutes take longest.
        for timeframe in reversed(Timeframe):
            for item in items:
                await self._save(item, timeframe, saved.get((item.id, timeframe)), finished[-1])

    async def _item(self, symbol: str, now: datetime) -> Instrument:
        try:
            return await self._instruments.from_symbol(Source.OWN, symbol, now)
        except InstrumentNotFoundError:
            item = Instrument(
                uuid4(), SAMPLES[symbol].kind, symbol, "MADE UP", "USD", Decimal(1), Decimal("0.01"),
                self._SINCE,
            )  # fmt: skip
            await self._instruments.add(item, {})
            await self._livedata.watch(item.id)
            return item

    async def _save(
        self, item: Instrument, timeframe: Timeframe, last: datetime | None, end: datetime
    ) -> None:
        length = self._DAYS.get(timeframe, self._USUAL)
        midnight = end.replace(hour=0, minute=0)  # a period may not begin in the middle of a trading day
        start = last or (max(self._SINCE, midnight - length) if length else self._SINCE)
        if start >= end:
            return
        found = await self._source.fetch(item.symbol, item.kind, timeframe, start, end)
        series = Series(item.id, timeframe, SAMPLE, self._source.adjustment)
        incoming = Incoming(series, start, end, found.bars, found.originals)
        await self._history.save(incoming, by=None)


class SampleOptions:
    """Option quotes and open interest of a day, made up like the prices of the shares.

    They are only for the readings on the screen Analytics. No option can be traded with them.
    """

    _SYMBOLS = ("DEMO1", "DEMO4")
    _BACK = timedelta(days=375)
    """A little more than the year that the readings compare with."""
    _LISTED = timedelta(days=60)
    _RATE = 0.04
    _STRIKES = range(-6, 7)

    def __init__(
        self,
        source: SampleHistory,
        instruments: InstrumentService,
        volatility: VolatilityService,
        interest: OptionsAnalyticsService,
        calendar: TradingCalendar,
        clock: Clock,
    ) -> None:
        self._source = source
        self._instruments = instruments
        self._volatility = volatility
        self._interest = interest
        self._calendar = calendar
        self._clock = clock

    async def update(self) -> None:
        """Adds the days that are missing. A stop does no harm: the next run goes on."""
        now = self._clock.now()
        sessions = [
            s for s in self._calendar.sessions(now - self._BACK - self._LISTED, now) if s.closes <= now
        ]
        for symbol in self._SYMBOLS:
            try:
                share = await self._instruments.from_symbol(Source.OWN, symbol, now)
            except InstrumentNotFoundError:
                continue  # its prices come first
            bars = await self._source.fetch(symbol, share.kind, Timeframe.D1, sessions[0].opens, now)
            closes = {bar.end: bar.close for bar in bars.bars}
            await self._list(share, sessions, closes)
            days = (now - sessions[0].opens).days
            levels = dict(await self._volatility.history(share.id, days=days, as_of=now))
            totals = dict(await self._interest.history(share.id, days=days, as_of=now))
            for session in sessions:
                if session.closes < now - self._BACK:
                    continue
                contracts = (
                    (await self._chain(share, session.closes))
                    if (levels.get(session.day) is None or totals.get(session.day) is None)
                    else ()
                )
                if not contracts:
                    continue
                if levels.get(session.day) is None and session.closes + self._AFTER <= now:
                    quotes = await asyncio.to_thread(
                        self._quotes, share, session, closes[session.closes], contracts
                    )
                    await self._volatility.record(quotes)
                known_at = datetime.combine(session.day + timedelta(days=1), time(12), UTC)
                if totals.get(session.day) is None and known_at <= now:
                    numbers = self._numbers(share, session, closes[session.closes], contracts)
                    await self._interest.record(
                        OpenInterestDay(share.id, session.day, known_at, SAMPLE, numbers)
                    )

    _AFTER = timedelta(minutes=5)

    async def _chain(self, share: Instrument, moment: datetime) -> Sequence[Instrument]:
        return (await self._instruments.chain(share.id, moment)).contracts

    async def _list(
        self, share: Instrument, sessions: Sequence[Session], closes: Mapping[datetime, Decimal]
    ) -> None:
        """New contracts twice a month, with strikes on both sides of the price of that day."""
        by_day = {session.day: session for session in sessions}
        friday = sessions[0].day + timedelta(days=(4 - sessions[0].day.weekday()) % 7)
        while (asked := friday - self._LISTED) <= sessions[-1].day:
            expiry, friday = friday, friday + timedelta(days=7)
            if (expiry.day - 1) // 7 not in (0, 2):
                continue  # only the first and the third Friday of a month
            day = next((one for one in by_day if one >= asked), None)
            while self._calendar.session(expiry) is None:
                expiry -= timedelta(days=1)  # a holiday
            if day is None or expiry <= day:
                continue
            session = by_day[day]
            if any(c.expiry == expiry for c in await self._chain(share, session.closes)):
                continue
            price = closes[session.closes]
            step = max(Decimal(1), (price / 20).quantize(Decimal(1)))
            middle = (price / step).quantize(Decimal(1)) * step
            names = [
                OptionName(share.symbol, expiry, right, middle + step * place)
                for place in self._STRIKES
                for right in Right
                if middle + step * place > 0
            ]
            await self._instruments.add_many(
                [
                    (
                        Instrument(
                            uuid4(), Kind.OPTION, name.compact, share.exchange, "USD", Decimal(100),
                            Decimal("0.01"), session.opens, underlying_id=share.id, expiry=expiry,
                            strike=name.strike, right=name.right,
                        ),
                        {},
                    )
                    for name in names
                ]
            )  # fmt: skip

    @staticmethod
    def _wave(name: str, day: date) -> float:
        """Moves slowly around zero, and is the same again for the same day."""
        found = 0.0
        for back in range(30):
            source = random.Random(f"{name} {day - timedelta(days=back)}")  # noqa: S311 - repeatable on purpose
            found += (source.random() - 0.5) * 0.85**back
        return found

    def _quotes(
        self, share: Instrument, session: Session, price: Decimal, contracts: Sequence[Instrument]
    ) -> QuoteDay:
        usual = SAMPLES[share.symbol].noise * 252**0.5
        contracts = [one for one in contracts if one.expiry != session.day]  # those have no time left
        level = usual * exp(0.35 * self._wave(f"{share.symbol} volatility", session.day) + 0.05)
        count, spot = len(contracts), float(price)
        strikes = np.array([float(one.strike or 0) for one in contracts])
        ends = [self._calendar.session(one.expiry or session.day) for one in contracts]
        years = [(end.closes - session.closes) / timedelta(days=365) if end else 0 for end in ends]
        terms = Terms(
            is_call=np.array([one.right is Right.CALL for one in contracts]),
            spot=np.full(count, spot),
            strike=strikes,
            years=np.array(years),
            rate=np.full(count, self._RATE),
            dividend_yield=np.zeros(count),
        )
        prices = american_price(terms, level * (1 - 0.4 * np.log(strikes / spot)))  # falls cost more
        quotes = []
        for one, value in zip(contracts, prices, strict=True):
            if not isfinite(value) or value < 0.05:
                quotes.append(option_days.OptionQuote(one.id, None, None))
                continue
            half = max(0.01, 0.01 * value)
            bid, ask = (Decimal(str(round(side, 2))) for side in (value - half, value + half))
            quotes.append(option_days.OptionQuote(one.id, bid, ask))
        at = session.closes
        return QuoteDay(share.id, at, at + self._AFTER, price, self._RATE, 0.0, SAMPLE, tuple(quotes))

    def _numbers(
        self, share: Instrument, session: Session, price: Decimal, contracts: Sequence[Instrument]
    ) -> tuple[ContractDay, ...]:
        found = []
        for one in contracts:
            away = log(float(one.strike or price) / float(price)) / 0.12
            age = min(1.0, (session.day - one.valid_from.date()).days / 40)
            mood = exp(self._wave(f"{share.symbol} {one.right}", session.day))
            interest = int(9000 * exp(-(away**2)) * age * mood)
            source = random.Random(f"{one.symbol} {session.day}")  # noqa: S311 - repeatable on purpose
            found.append(ContractDay(one.id, interest, int(interest * source.uniform(0.05, 0.3))))
        return tuple(found)


class StoredBars:
    """Lets the scanner read the last bars of many instruments."""

    def __init__(
        self,
        history: HistoryService,
        instruments: InstrumentService,
        calendar: TradingCalendar,
        events: MarketEventService,
        livedata: LiveDataService,
    ) -> None:
        self._livedata = livedata
        self._history = history
        self._instruments = instruments
        self._calendar = calendar
        self._events = events

    async def recent(
        self,
        instrument_ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        prices: str,
        count: int,
        *,
        as_of: datetime,
    ) -> list[View]:
        adjustment = Adjustment(prices)
        finished = self._finished(timeframe, count, as_of)
        first = datetime.fromtimestamp(finished[0], UTC)
        found = await self._history.columns(instrument_ids, timeframe, source, adjustment, first, as_of=as_of)

        known = await self._instruments.get_many(instrument_ids, as_of)
        splits: dict[UUID, list[datetime]] = {}
        if adjustment is Adjustment.RAW:
            ids = {item for i in known.values() for item in (i.id, i.underlying_id) if item is not None}
            splits = await self._events.splits_of_many(sorted(ids), first, as_of, as_of=as_of)
        views = []
        for instrument_id in instrument_ids:
            view = View(instrument_id, as_of, Bars.of([]), source, prices)
            item, columns = known.get(instrument_id), found.get(instrument_id)
            if item is not None and timeframe in LIVE_TIMEFRAMES:
                columns = await self._with_live(instrument_id, timeframe, columns, first, as_of)
            if item is None:
                view = replace(view, problem="this instrument is not known")
            elif item.kind is Kind.FUTURE:
                view = replace(view, problem="the trading hours of futures are not set up yet")
            elif columns is not None:
                own = [day for i in (item.id, item.underlying_id) if i for day in splits.get(i, [])]
                behind = len(finished) - int(np.searchsorted(finished, columns.start[-1], side="right"))
                view = replace(view, bars=_after_split(columns, own), behind=behind)
            views.append(view)
        return views

    async def _with_live(
        self,
        instrument_id: UUID,
        timeframe: Timeframe,
        saved: Columns | None,
        first: datetime,
        as_of: datetime,
    ) -> Columns | None:
        """Adds the bars of today that were built from live prices, after the last saved one."""
        length = timeframe.length or timedelta(0)
        start = first if saved is None else datetime.fromtimestamp(saved.start[-1], UTC) + length
        new = await self._livedata.bars(instrument_id, timeframe, start, as_of, as_of=as_of)
        if not new:
            return saved
        live = Bars.of(new)
        lines = (live.time, live.open, live.high, live.low, live.close, live.volume)
        if saved is None:
            return Columns(*lines)
        old = (saved.start, saved.open, saved.high, saved.low, saved.close, saved.volume)
        return Columns(*(np.concatenate(pair) for pair in zip(old, lines, strict=True)))

    def _finished(self, timeframe: Timeframe, count: int, as_of: datetime) -> list[float]:
        """When each finished bar began. A tenth more than asked, because single bars can be missing."""
        normal_day = len(self._calendar.next_session(as_of - timedelta(days=10)).bar_times(timeframe))
        days = count * 11 // 10 // normal_day + 5
        start = max(as_of - timedelta(days=days * 3 // 2 + 10), _FIRST_DAY)
        sessions = self._calendar.sessions(start, as_of)
        bars = (bar for session in sessions for bar in session.bar_times(timeframe))
        return [begin.timestamp() for begin, end in bars if end <= as_of]


def _after_split(columns: Columns, splits: Sequence[datetime]) -> Bars:
    """Raw prices from before a split cannot be compared with those after it."""
    cut = 0
    if splits:
        midnight = datetime.combine(max(splits).astimezone(_NEW_YORK), time(), _NEW_YORK)
        cut = int(np.searchsorted(columns.start, midnight.timestamp()))
    lines = (columns.start, columns.open, columns.high, columns.low, columns.close, columns.volume)
    return Bars(*(line[cut:] for line in lines))


class KnownMeasures:
    """Lets conditions use the results of the analytics by name."""

    _VOLATILITY = frozenset(
        {
            "implied_volatility",
            "implied_volatility_change",
            "historical_volatility",
            "forecast_volatility",
            "risk_premium",
        }
    )
    _OPTIONS = frozenset(
        {
            "build_up_calls",
            "build_up_puts",
            "ratio_interest",
            "ratio_volume",
            "ratio_modified",
            "unwinding",
            "combined",
        }
    )

    def __init__(
        self, volatility: VolatilityService, options: OptionsAnalyticsService, signals: ModelSignals
    ) -> None:
        self._volatility = volatility
        self._options = options
        self._signals = signals

    @property
    def names(self) -> frozenset[str]:
        return self._VOLATILITY | self._OPTIONS | {"seasonality", "rotation", "model"}

    async def read(
        self, instrument_id: UUID, wanted: Collection[MeasureValue], view: View
    ) -> dict[MeasureValue, Measure]:
        """Each report is made only if one of its measures is asked for."""
        names = {item.name for item in wanted}
        base = (view.source, Adjustment(view.prices))
        found: dict[str, Measure] = {}
        if names & self._VOLATILITY:
            report = await self._volatility.report(instrument_id, *base, as_of=view.as_of)
            found |= {measure.name: measure for measure in report.measures}
            implied, place = report.implied, report.place
            percentile = {"percentile": place.percentile if place else None}
            found[implied.name] = replace(implied, details={**implied.details, **percentile})
        if names & self._OPTIONS:
            options = await self._options.report(instrument_id, *base, as_of=view.as_of)
            found |= {measure.name: measure for measure in options.measures}
        if "seasonality" in names:
            seasons = await self._options.seasonality(instrument_id, *base, as_of=view.as_of)
            found["seasonality"] = seasons.today
        result = {item: found[item.name] for item in wanted if item.name in found}
        for item in wanted:
            if item.name == "rotation" and item.benchmark is not None:
                rotation = await self._options.rotation(
                    instrument_id, item.benchmark, *base, as_of=view.as_of
                )
                result[item] = rotation.measure
            if item.name == "model" and item.model is not None:
                result[item] = await self._ask(item.model, instrument_id, view.as_of)
        return result

    async def _ask(self, model_id: UUID, instrument_id: UUID, as_of: datetime) -> Measure:
        """A model gives a number like any other measure. What becomes of it is decided by the strategy."""
        answer = await self._signals.read(instrument_id, model_id, as_of)
        if answer.value is None:
            return Measure.missing("model", as_of, answer.reason)
        value = answer.value
        return Measure("model", value, 2 * value - 1, as_of, answer.known_at, answer.source, 1, Quality.GOOD)


class StrategyEvents:
    """Lets a strategy see the next event of a kind."""

    _FIXED_DATES = frozenset({EventKind.CENTRAL_BANK, EventKind.INFLATION, EventKind.JOBS})
    """These are published long before. If none is known, the calendar was not filled in."""

    def __init__(self, events: MarketEventService) -> None:
        self._events = events

    async def next(
        self, instrument_id: UUID, kind: str, as_of: datetime
    ) -> datetime | Literal["none", "unknown"]:
        wanted = EventKind(kind)
        if wanted is EventKind.EARNINGS:
            earnings = await self._events.next_earnings(instrument_id, as_of=as_of)
            if earnings.at is not None:
                return earnings.at
            return "none" if earnings.status == "none" else "unknown"
        found = await self._events.between(instrument_id, as_of, as_of + _QUARTER, as_of=as_of)
        dates = [event.starts_at for event in found if event.kind is wanted and event.starts_at >= as_of]
        if dates:
            return min(dates)
        return "unknown" if wanted in self._FIXED_DATES else "none"


class LiveOptions:
    """The options of one share with prices and Greeks. New contracts are added to our list."""

    _DAYS = timedelta(days=100)
    _RANGE = Decimal("0.3")
    """Strikes up to 30% away from the price of the share (my choice)."""
    _KEEP = timedelta(seconds=10)
    _TICK = Decimal("0.05")
    """Allowed for every option below 3 dollars. The exact step of each contract is UNVERIFIED (U-023)."""

    def __init__(
        self,
        prices: AlpacaPrices,
        login: BrokerLogin,
        instruments: InstrumentService,
        livedata: LiveDataService,
        max_age: timedelta,
    ) -> None:
        self._prices = prices
        self._login = login
        self._instruments = instruments
        self._livedata = livedata
        self._max_age = max_age
        self._kept: dict[UUID, tuple[datetime, dict[UUID, tuple[Instrument, OptionPrice]]]] = {}

    async def quotes(self, underlying_id: UUID, as_of: datetime) -> Sequence[OptionQuote]:
        found = []
        for item, price in (await self.chain(underlying_id, as_of)).values():
            if item.right is None or item.expiry is None or item.strike is None:
                continue
            is_new = as_of - price.quoted_at <= self._max_age
            bid, ask = (price.bid, price.ask) if is_new else (None, None)
            found.append(OptionQuote(item.id, item.right, item.expiry, item.strike, bid, ask, price.delta))
        return found

    async def chain(self, underlying_id: UUID, as_of: datetime) -> dict[UUID, tuple[Instrument, OptionPrice]]:
        """Nothing if there is no answer. Then no contract is chosen, and risk knows no Greeks."""
        kept = self._kept.get(underlying_id)
        if kept is not None and timedelta(0) <= as_of - kept[0] < self._KEEP:
            return kept[1]
        try:
            found = await self._read(underlying_id, as_of)
        except (BrokerError, InstrumentError):
            _LOGGER.warning("options.no_prices", exc_info=True)
            found = {}
        self._kept[underlying_id] = as_of, found
        return found

    async def _read(self, underlying_id: UUID, as_of: datetime) -> dict[UUID, tuple[Instrument, OptionPrice]]:
        middle = next(
            (_middle(p.price) for p in await self._livedata.prices() if p.instrument_id == underlying_id),
            None,
        )
        if middle is None or await self._login.account() is None:
            return {}
        share = await self._instruments.to_symbol(underlying_id, Source.ALPACA, as_of)
        today = as_of.astimezone(_NEW_YORK).date()
        strikes = middle * (1 - self._RANGE), middle * (1 + self._RANGE)
        prices = await self._prices.chain(share, today, today + self._DAYS, *strikes)
        known = {item.symbol: item for item in await self._contracts(underlying_id, as_of)}
        new = [self._contract(p.symbol, underlying_id, as_of) for p in prices if p.symbol not in known]
        usual = [item for item in new if OptionName.parse(item.symbol).root == share.replace(".", "")]
        if usual:
            await self._instruments.add_many([(item, {Source.ALPACA: item.symbol}) for item in usual])
            known |= {item.symbol: item for item in usual}
        return {known[p.symbol].id: (known[p.symbol], p) for p in prices if p.symbol in known}

    async def _contracts(self, underlying_id: UUID, as_of: datetime) -> Sequence[Instrument]:
        return (await self._instruments.chain(underlying_id, as_of)).contracts

    def _contract(self, symbol: str, underlying_id: UUID, now: datetime) -> Instrument:
        name = OptionName.parse(symbol)
        return Instrument(
            new_id(), Kind.OPTION, symbol, "OPRA", "USD", Decimal(100), self._TICK, now, None, underlying_id,
            name.expiry, name.strike, name.right,
        )  # fmt: skip


def _middle(price: LivePrice | None) -> Decimal | None:
    if price is None or price.bid is None or price.ask is None:
        return None
    return (price.bid + price.ask) / 2


class LiveMarks:
    """Values what is held with the newest known price, also after the market has closed.

    The time of the price is shown with it. Greeks of options join with the first broker (T064).
    """

    def __init__(self, livedata: LiveDataService) -> None:
        self._livedata = livedata

    async def marks(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Mark]:
        found = {}
        for item in await self._livedata.prices():
            price = item.price
            if item.instrument_id not in instrument_ids or price is None:
                continue
            if item.status in {PriceStatus.BAD, PriceStatus.MISSING}:
                continue
            middle = (price.bid + price.ask) / 2 if price.bid and price.ask else price.last
            found[item.instrument_id] = Mark(middle, price.priced_at)
        return found


class MinutePrices:
    """The saved minute bars of watched instruments, to find the best and worst moment of a trade."""

    def __init__(self, livedata: LiveDataService, clock: Clock) -> None:
        self._livedata = livedata
        self._clock = clock

    async def bars(self, instrument_id: UUID, start: datetime, end: datetime) -> Sequence[Bar]:
        return await self._livedata.bars(instrument_id, Timeframe.M1, start, end, as_of=self._clock.now())


class Evidence:
    """A whole backtest with costs shows that a strategy was tested. A passed final test shows the rest."""

    def __init__(self, database: Database) -> None:
        self._backtests = SavedBacktests(database)
        self.validations: ValidationService | None = None
        """Set right after it is made, because it needs the strategies itself."""

    async def shows(self, version_id: UUID, state: State, evidence_id: UUID) -> bool:
        if state is State.TESTED:
            found = await self._backtests.get(evidence_id)
            return found is not None and is_real_test(found, version_id)
        if state is State.VALIDATED and self.validations is not None:
            return await self.validations.shows(evidence_id, version_id)
        return False

    async def covers(self, version_id: UUID, values: Mapping[str, object]) -> bool:
        return self.validations is not None and await self.validations.proven(version_id, values)


class StrategySubjects:
    """What a check has to know about a strategy."""

    def __init__(self, strategies: StrategyService, models: ModelStore) -> None:
        self._strategies = strategies
        self._models = models

    async def strategy_of(self, version_id: UUID) -> UUID:
        return (await self._strategies.get(version_id)).strategy_id

    async def space_of(self, version_id: UUID) -> Space:
        return (await self._strategies.get(version_id)).document.space

    async def written(self, version_id: UUID, values: Mapping[str, object]) -> str:
        return (await self.space_of(version_id)).values_to_json(values)

    async def about(self, version_id: UUID, values: Mapping[str, object]) -> Subject:
        version = await self._strategies.get(version_id)
        ready = await self._strategies.compiler.compile(version.document, version.instrument_ids, values)
        space = version.document.space
        return Subject(
            version.strategy_id,
            rules_hash(version.document),
            version.instrument_ids,
            space.values_to_json(ready.values),
            tuple(_one_step_away(space, ready.values)),
            await self._learned_until(version.document),
        )

    async def _learned_until(self, document: Document) -> date | None:
        """The last day that a model of this strategy has seen."""
        found = [await self._models.model(key) for key in _models_in(json.loads(document.to_text()))]
        return max((model.wish.end for model in found if model is not None), default=None)


def _models_in(rules: object) -> Iterator[UUID]:
    """Every model that is named anywhere in the rules."""
    if isinstance(rules, dict):
        if rules.get("measure") == "model" and "model" in rules:
            yield UUID(str(rules["model"]))
        rules = list(rules.values())
    if isinstance(rules, list):
        for part in rules:
            yield from _models_in(part)


def rules_hash(document: Document) -> str:
    """Without the name and the values that were chosen, so that a copy of a strategy is found."""
    rules = json.loads(document.to_text())
    del rules["name"]
    for parameter in rules.get("parameters", {}).values():
        del parameter["default"]
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def _one_step_away(space: Space, values: Mapping[str, ParameterValue]) -> Iterator[Mapping[str, object]]:
    for item in space.definitions:
        if item.type not in {ParameterType.INT, ParameterType.DECIMAL} or item.step is None:
            continue
        for step in (-item.step, item.step):
            changed = {**values, item.name: cast(Decimal, values[item.name]) + step}
            with suppress(ParameterError):  # it is outside the range
                yield space.check(changed)


class PlanReturns:
    """The daily returns of instruments from their saved prices, and of strategies from their backtests."""

    def __init__(
        self, history: HistoryService, instruments: InstrumentService, strategies: StrategyService,
        backtests: BacktestService,
    ) -> None:  # fmt: skip
        self._history = history
        self._instruments = instruments
        self._strategies = strategies
        self._backtests = backtests

    async def load(self, wish: Wish, now: datetime) -> Material:
        names: list[str] = []
        lines: list[Mapping[date, float]] = []
        data = {}
        for item in wish.items:
            is_share = item.kind is ItemKind.INSTRUMENT
            name, line, data_hash = await (self._prices if is_share else self._strategy)(item.id, wish, now)
            while name in names:
                name += "'"
            names.append(name)
            lines.append({day: value for day, value in line.items() if wish.start <= day <= wish.end})
            data[name] = data_hash
        days = sorted(set.intersection(*(set(line) for line in lines)))
        left_out = len(set().union(*lines)) - len(days)
        notes = [f"{left_out} days are left out, because not all of them have a result."] if left_out else []
        if wish.prices == Adjustment.SPLIT:
            notes.append("Dividends are left out, because the prices are adjusted only for splits.")
        table = np.array([[line[day] for line in lines] for day in days], dtype=np.float64)
        return Material(tuple(names), tuple(days), table.reshape(len(days), len(lines)), data, tuple(notes))

    async def _prices(
        self, instrument_id: UUID, wish: Wish, now: datetime
    ) -> tuple[str, Mapping[date, float], str]:
        first, last = (datetime.combine(day, time(), _NEW_YORK) for day in (wish.start, wish.end))
        series = Series(instrument_id, Timeframe.D1, wish.source, Adjustment(wish.prices))
        found = await self._history.bars(series, first, last + timedelta(days=1), as_of=now)
        item = (await self._instruments.get_many([instrument_id], now))[instrument_id]
        pairs = pairwise(found.bars)
        return (
            item.symbol,
            {in_new_york(b.start): float(b.close / a.close) - 1 for a, b in pairs},
            found.data_hash,
        )

    async def _strategy(
        self, backtest_id: UUID, wish: Wish, now: datetime
    ) -> tuple[str, Mapping[date, float], str]:
        item = await self._backtests.get(backtest_id)
        if item.result is None:
            raise PortfolioPlanError("This backtest is not finished or has no result.")
        if not is_real_test(item, item.setup.version_id):
            raise PortfolioPlanError(
                "Use a backtest by the whole trading loop, with costs and closed trades."
            )
        version = await self._strategies.get(item.setup.version_id)
        text = json.dumps(dict(item.result.data), sort_keys=True)
        name = f"{version.document.name}, version {version.number}"
        return name, returns_of(item.result), hashlib.sha256(text.encode()).hexdigest()


def limits_hash(settings: Settings) -> str:
    """The owner's limits decide what a test may do, so each result remembers them."""
    text = settings.order_limits.model_dump_json() + settings.risk_limits.model_dump_json()
    return hashlib.sha256(text.encode()).hexdigest()


def code_version() -> str:
    """Changes with every change of our code, so an old result is never mixed up with a new one."""
    found, root = hashlib.sha256(), Path(quantdesk.__file__).parent
    for path in sorted(root.rglob("*.py")):
        found.update(str(path.relative_to(root)).encode() + path.read_bytes())
    return f"{quantdesk.__version__}+{found.hexdigest()[:12]}"


@dataclass(frozen=True, slots=True)
class Daily:
    """How much is traded on a normal day, and how far the price moves. None if it is not known."""

    volume: Decimal | None = None
    volatility: Decimal | None = None


class DailyFacts:
    """The last month of saved daily bars. Old or missing data gives no answer."""

    _DAYS = 21
    _MOST_BEHIND = 3

    def __init__(self, bars: StoredBars, history: HistoryService) -> None:
        self._bars = bars
        self._history = history
        self._known: dict[tuple[UUID, date], Daily] = {}
        self._spans: dict[tuple[UUID, date], list[Span]] = {}

    async def spans(self, instrument_id: UUID, as_of: datetime) -> list[Span]:
        """The volume of the days before this one, in the shortest bars that are saved."""
        midnight = datetime.combine(as_of.astimezone(_NEW_YORK), time(), _NEW_YORK)
        key = (instrument_id, midnight.date())
        if not self._spans.get(key):
            self._spans[key] = await self._volumes(instrument_id, midnight)
        return self._spans[key]

    async def _volumes(self, instrument_id: UUID, midnight: datetime) -> list[Span]:
        batches = [
            batch
            for batch in await self._history.batches(instrument_id)
            if batch.accepted and batch.series.timeframe in _SHORT_BARS
        ]
        if not batches:
            return []
        series = max(batches, key=lambda batch: (batch.created_at, str(batch.id))).series
        try:
            found = await self._history.bars(series, midnight - _VOLUME_DAYS, midnight, as_of=midnight)
        except NoHistoryError:
            return []
        return [Span(bar.start, bar.end, bar.volume) for bar in found.bars]

    async def of(self, instrument_id: UUID, as_of: datetime) -> Daily:
        """What was found is kept for the day, because it is asked for at every price."""
        key = (instrument_id, as_of.astimezone(_NEW_YORK).date())
        if key not in self._known:
            found = await self._read(instrument_id, as_of)
            if found.volume is None:
                return found
            self._known[key] = found
        return self._known[key]

    async def _read(self, instrument_id: UUID, as_of: datetime) -> Daily:
        batches = [
            batch
            for batch in await self._history.batches(instrument_id)
            if batch.accepted and batch.series.timeframe is Timeframe.D1
        ]
        if not batches:
            return Daily()
        series = max(batches, key=lambda batch: batch.created_at).series
        (view,) = await self._bars.recent(
            [instrument_id], Timeframe.D1, series.source, series.adjustment, self._DAYS, as_of=as_of
        )
        close, volume = view.bars.close[-self._DAYS :], view.bars.volume[-self._DAYS :]
        if view.problem or view.behind > self._MOST_BEHIND or len(close) < self._DAYS or close.min() <= 0:
            return Daily()
        spread = float(np.std(np.diff(np.log(close)), ddof=1))
        return Daily(Decimal(int(volume.mean())), Decimal(str(round(spread, 6))))


class UsualCosts:
    """What the simulated broker charges: the price lists of the real brokers and our slippage model."""

    def __init__(self, costs: CostService, daily: DailyFacts) -> None:
        self._costs = costs
        self._daily = daily
        self._shown = ShownPrice()

    async def price(self, item: Instrument, side: Side, quantity: Decimal, quote: Quote) -> Decimal | None:
        shown = await self._shown.price(item, side, quantity, quote)
        known = await self._daily.of(item.id, quote.quoted_at)
        if shown is None or not known.volume or known.volatility is None:
            return shown
        market = Market(quote.bid, quote.ask, known.volume, known.volatility)
        return expected_price(SquareRootImpact(START_K), side, quantity, market, item.tick_size)

    async def fees(
        self, item: Instrument, side: Side, quantity: Decimal, price: Decimal, at: datetime
    ) -> Decimal | None:
        broker = _price_list(item)
        day = at.astimezone(_NEW_YORK).date()
        return self._costs.total([self._costs.order(broker, item, side, quantity, price, day)])


def _price_list(item: Instrument, broker: BrokerName = BrokerName.SIMULATED) -> str:
    """The simulated broker charges like the real one that can trade this."""
    if broker is BrokerName.IBKR or item.kind is Kind.FUTURE:
        return "ibkr"
    return "alpaca"


class LiveFacts:
    """What risk needs to know of the market. Futures margins join with T065."""

    _USABLE = frozenset({PriceStatus.FRESH, PriceStatus.STALE})
    """Risk looks at the age itself."""

    def __init__(
        self,
        livedata: LiveDataService,
        instruments: InstrumentService,
        daily: DailyFacts,
        costs: CostService,
        brokers: BrokerService,
        options: LiveOptions,
        limits: OrderLimits,
    ) -> None:
        self._options = options
        self._most = limits.max_share_of_daily_volume
        self._livedata = livedata
        self._instruments = instruments
        self._daily = daily
        self._costs = costs
        self._brokers = brokers

    async def facts(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Facts]:
        known = await self._instruments.get_many(sorted(instrument_ids), as_of)
        under = {item.underlying_id for item in known.values() if item.underlying_id} - known.keys()
        known |= await self._instruments.get_many(sorted(under), as_of)
        found = {}
        for watched in await self._livedata.prices():
            item, price = known.get(watched.instrument_id), watched.price
            if item is None or price is None:
                continue
            usable = watched.status in self._USABLE
            daily = await self._daily.of(item.id, as_of)
            bid, ask = (price.bid, price.ask) if usable else (None, None)
            delta, gamma = await self._greeks(item, as_of)
            room = room_for(daily.volatility, self._most)
            found[item.id] = Facts(item, bid, ask, price.priced_at, daily.volume, delta, gamma, room=room)
        return found

    async def _greeks(self, item: Instrument, as_of: datetime) -> tuple[Decimal | None, Decimal | None]:
        if item.kind is not Kind.OPTION or item.underlying_id is None:
            return None, None
        _, price = (await self._options.chain(item.underlying_id, as_of)).get(item.id, (item, None))
        return (price.delta, price.gamma) if price else (None, None)

    async def daily_volatility(self, instrument_id: UUID, as_of: datetime) -> Decimal | None:
        return (await self._daily.of(instrument_id, as_of)).volatility

    async def usual_volume(self, instrument_id: UUID, as_of: datetime) -> Sequence[Span]:
        return await self._daily.spans(instrument_id, as_of)

    async def fees_per_unit(self, intent: OrderIntent, as_of: datetime) -> Decimal | None:
        limit = intent.limit_price
        if limit is None:
            return None
        broker = next(
            (c.broker for c in await self._brokers.connections() if c.account_id == intent.account_id), None
        )
        if broker is None:
            return None
        day = as_of.astimezone(_NEW_YORK).date()
        orders = []
        for leg in intent.legs:
            item = await self._instruments.get(leg.instrument_id, as_of)
            # For several legs the limit is a net price. The fees of a sale depend on it only a little.
            orders.append(
                self._costs.order(_price_list(item, broker), item, leg.side, leg.quantity, abs(limit), day)
            )
        return self._costs.total(orders) / units_of(intent.legs)


class LedgerTrades:
    """Lets the engine see the trades of a strategy. The ledger is the only source of them."""

    def __init__(self, books: PortfolioReader) -> None:
        self._books = books
        self._known: dict[UUID, tuple[int, Finder]] = {}

    async def of(self, run: Run, since: datetime) -> Trades:
        mine = [t for t in await self._all(run.account_id) if t.strategy_version_id == run.version_id]
        return Trades(
            held=tuple(
                Held(
                    trade.entry_id,
                    trade.opened_at,
                    {item: quantity for item, quantity in trade.held.items() if quantity},
                    trade.money,
                    max(abs(moment.money) for moment in trade.moments),
                )
                for trade in mine
                if trade.closed_at is None and trade.entry_id is not None
            ),
            results=tuple(
                trade.money for trade in mine if trade.closed_at is not None and trade.opened_at >= since
            ),
        )

    async def _all(self, account_id: UUID) -> list[Trade]:
        """Only the new lines are read. Their numbers have no gap."""
        done, finder = self._known.get(account_id, (0, Finder()))
        newest = await self._books.history(account_id, newest=1)
        number = newest[-1].number if newest else 0
        if number > done:
            lines = await self._books.history(account_id, newest=number - done)
            if lines[0].number > done + 1:  # more came in between the two questions
                lines = await self._books.history(account_id)
            for saved in lines:
                if saved.number > done:
                    finder.take(saved)
                    done = saved.number
            self._known[account_id] = done, finder
        return finder.trades


class LiveList:
    """Asks for live prices of what the strategies look at."""

    def __init__(self, livedata: LiveDataService) -> None:
        self._livedata = livedata

    async def watch(self, instrument_ids: Sequence[UUID]) -> None:
        known = {item.instrument_id for item in await self._livedata.prices()}
        for instrument_id in instrument_ids:
            if instrument_id not in known:
                await self._livedata.watch(instrument_id)


class EmergencyState:
    """Tells the engine the level in the words of the strategies."""

    def __init__(self, emergency: EmergencyService) -> None:
        self._emergency = emergency

    async def level(self, account_id: UUID) -> Emergency:
        return Emergency(await self._emergency.level(account_id))


class CleanRecords:
    """An account goes back to normal only after a comparison without differences."""

    def __init__(self, database: Database, brokers: BrokerService) -> None:
        self._orders = SavedOrders(database)
        self._brokers = brokers

    async def agree_since(self, account_id: UUID, since: datetime) -> bool:
        check = await self._orders.last_check(account_id)
        return check is not None and check.is_clean and check.at > since

    async def is_connected(self, account_id: UUID) -> bool:
        return any(c.account_id == account_id and not c.locked for c in await self._brokers.connections())


class Alerts:
    """Tells people through the database, or directly if it does not answer."""

    _SECONDS = 3

    def __init__(self, notifications: NotificationService) -> None:
        self._notifications = notifications

    async def tell(self, code: str, title: str, text: str) -> None:
        notice = Notice(Severity.CRITICAL, code, title, text)
        try:
            async with asyncio.timeout(self._SECONDS):
                await self._notifications.raise_alert(notice)
        except (SQLAlchemyError, OSError):
            await self._notifications.send_directly(notice)


SOURCES = {
    BrokerName.SIMULATED: Source.OWN,
    BrokerName.ALPACA: Source.ALPACA,
    BrokerName.IBKR: Source.IBKR,
}
"""Whose names each broker uses."""


class Program(StrEnum):
    """Each program needs its own number at IB Gateway. Only the one that sent an order can cancel it."""

    TRADER = "trader"
    WATCHDOG = "watchdog"
    OTHER = "other"

    def seat(self) -> int:
        """Always the same for those that send orders, also after a new start."""
        return {"trader": 11, "watchdog": 12}.get(self) or next(_FREE_SEATS)


_FREE_SEATS = cycle(range(40, 60))


type BookOf = Callable[[Source], InstrumentBook]


def broker_builders(
    settings: Settings,
    clock: Clock,
    book_of: BookOf,
    terms: UsualCosts,
    program: Program,
    learn: Learn = forget,
) -> dict[BrokerName, Builder]:
    """The trader and the watchdog each make their own connections with them."""

    async def alpaca(account_id: UUID, login: Mapping[str, str]) -> BrokerPort:
        names = book_of(Source.ALPACA)
        return AlpacaBroker(account_id, _known_secrets(login), clock, names, address=settings.brokers.alpaca)

    async def ibkr(account_id: UUID, login: Mapping[str, str]) -> BrokerPort:
        names, address = book_of(Source.IBKR), settings.brokers.ibkr
        return IbkrBroker(
            account_id, login, clock, names, address=address, client_id=program.seat(), learn=learn
        )

    return {
        BrokerName.SIMULATED: _simulated(settings, clock, book_of(Source.OWN), terms),
        BrokerName.ALPACA: alpaca,
        BrokerName.IBKR: ibkr,
    }


def _simulated(settings: Settings, clock: Clock, book: InstrumentBook, terms: UsualCosts) -> Builder:
    async def build(account_id: UUID, login: Login) -> BrokerPort:
        try:
            cash = Decimal(login["cash"])
        except (KeyError, InvalidOperation):
            cash = Decimal(0)
        if set(login) != {"cash"} or not cash.is_finite() or not 0 < cash <= _MOST_CASH:
            raise ConnectionSettingsError("Give the simulated broker the amount of cash it starts with.")
        books = InFile(settings.brokers.directory / f"{account_id}.json")
        books.create(cash)
        return SimulatedBroker(account_id, clock, book, books, terms)

    return build


SHARE_FEES = "alpaca"
"""Whose price list agents learn with."""


def share_fee(
    costs: CostService, item: Instrument, is_buy: bool, shares: float, price: float, day: date
) -> float:
    side = Side.BUY if is_buy else Side.SELL
    order = costs.order(SHARE_FEES, item, side, Decimal(str(shares)), Decimal(str(price)), day)
    return float(costs.total([order]))


class ShareFees:
    """The fees of the broker, for agents that learn by trading."""

    def __init__(self, instruments: InstrumentService, costs: CostService, clock: Clock) -> None:
        self._instruments = instruments
        self._costs = costs
        self._clock = clock

    async def of(self, instrument_id: UUID) -> Fee:
        item = await self._instruments.get(instrument_id, self._clock.now())
        if item.kind not in {Kind.SHARE, Kind.ETF}:
            raise ModelInputError("An agent can only trade shares and funds.")
        return partial(share_fee, self._costs, item)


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
    risk: RiskService
    instruments: InstrumentService
    calendar: TradingCalendar
    market_events: MarketEventService
    history: HistoryService
    downloads: Downloads
    max_price_age: timedelta
    livedata: LiveDataService
    costs: CostService
    slippage: SlippageService
    price_source: PriceSource
    price_login: BrokerLogin | None
    """Without this login real prices do not arrive, and every price is missing. None: none is needed."""
    samples: Samples
    sample_options: SampleOptions
    gateway: IbkrGateway
    http: AsyncClient
    parameters: ParameterService
    indicators: IndicatorService
    volatility: VolatilityService
    features: FeatureService
    options_analytics: OptionsAnalyticsService
    scanner: ScannerService
    measures: KnownMeasures
    strategy_events: StrategyEvents
    strategies: StrategyService
    backtests: BacktestService
    validations: ValidationService
    optimizations: OptimizeService
    plans: PlanService
    model_parts: ModelParts
    models: ModelService
    model_watch: ModelWatch
    portfolio: PortfolioService
    performance: PerformanceService
    daily: DailyFacts
    brokers: BrokerService
    orders: OrderService
    engine: Engine
    emergency: EmergencyService
    notifications: NotificationService
    operations: OperationsService

    async def close(self) -> None:
        await self.brokers.close()
        self.gateway.close()
        await self.http.aclose()
        await self.redis.aclose()
        await self.database.close()


def build_container(
    settings: Settings, clock: Clock | None = None, program: Program = Program.OTHER
) -> Container:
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
    options_analytics = OptionsAnalyticsService(
        database,
        clock,
        calendar,
        instruments,
        history,
        volatility,
        company_events,
        market_events,
        EntrySize(settings.order_limits),
    )
    secrets, http = SecretStore(database, clock, box), AsyncClient()
    login = BrokerLogin(database, secrets, BrokerName.ALPACA)
    ibkr_login = BrokerLogin(database, secrets, BrokerName.IBKR)
    gateway = IbkrGateway(ibkr_login.read, settings.brokers.ibkr)
    alpaca = AlpacaHistory(http, login.keys, calendar, clock)
    max_price_age = timedelta(seconds=settings.order_limits.max_price_age_seconds)
    made_up, live_source = SampleHistory(calendar), settings.live_prices.source
    minutes = RecentMinutes(made_up if live_source == SAMPLE else alpaca, instruments, clock)
    livedata = LiveDataService(database, clock, calendar, max_price_age, minutes)
    learn, ibkr_names = partial(instruments.add_name, Source.IBKR), Names(instruments, Source.IBKR, clock)
    samples = Samples(made_up, instruments, history, livedata, calendar, clock)
    prices = AlpacaPrices(
        http,
        login.keys,
        Names(instruments, Source.ALPACA, clock),
        clock,
        stock_feed=settings.live_prices.stock_feed,
        option_feed=settings.live_prices.option_feed,
    )
    live_prices: dict[str, PriceSource] = {
        SAMPLE: SamplePrices(samples, clock),
        "alpaca": prices,
        "ibkr": IbkrPrices(gateway.reach, Contracts(ibkr_names, learn), ibkr_names, clock),
    }
    options = LiveOptions(prices, login, instruments, livedata, max_price_age)
    bars = StoredBars(history, instruments, calendar, market_events, livedata)
    features = FeatureService(database, clock, calendar, history, indicators, volatility, market_events)
    lucky, version = float(settings.gates.random_data_test.max_false_pass_rate), code_version()
    costs, saved_models = CostService.load(), SavedRuns(database)
    model_parts = ModelParts(
        saved_models, features, history, ShareFees(instruments, costs, clock), clock,
        settings.gates.validation, lucky, version,
    )  # fmt: skip
    signals = ModelSignals(model_parts, saved_models, calendar)
    measures = KnownMeasures(volatility, options_analytics, signals)
    strategy_events = StrategyEvents(market_events)
    evaluator = Evaluator(indicators, measures, strategy_events)
    runner = StrategyRunner(evaluator, bars, options, SavedActions(database))
    evidence = Evidence(database)
    strategies = StrategyService(
        database, clock, Compiler(indicators, measures, instruments), runner, indicators, evidence
    )
    subjects, limits = StrategySubjects(strategies, saved_models), limits_hash(settings)
    finals = FinalTests(SavedFinals(database), subjects, clock)
    trials = TrialBook(SavedTrials(database), subjects, clock, version)
    backtests = BacktestService(
        BacktestParts(SavedBacktests(database), strategies, finals, trials, clock, version, limits)
    )
    whole = settings.risk_limits.portfolio
    validations = evidence.validations = ValidationService(
        ValidationParts(
            SavedValidations(database),
            trials,
            finals,
            finals,
            subjects,
            clock,
            settings.gates.validation,
            version,
            limits,
        )
    )
    portfolio = PortfolioService(database, clock, instruments, LiveMarks(livedata))
    daily = DailyFacts(bars, history)
    brokers = BrokerService(
        database,
        clock,
        secrets,
        broker_builders(
            settings,
            clock,
            lambda source: Names(instruments, source, clock),
            UsualCosts(costs, daily),
            program,
            learn,
        ),
    )
    risk = RiskService(
        RiskEngine(settings.order_limits, settings.risk_limits),
        SavedDecisions(database),
        market_events,
        clock,
    )
    ask = settings.risk_limits.live.require_approval_per_order
    facts = LiveFacts(livedata, instruments, daily, costs, brokers, options, settings.order_limits)
    emergency = EmergencyService(
        database,
        clock,
        Files(settings.emergency.directory),
        Alerts(notifications),
        CleanRecords(database, brokers),
    )
    slippage = SlippageService(database, instruments, settings.order_limits)
    orders = OrderService(
        OrderParts(
            SavedOrders(database),
            brokers,
            risk,
            portfolio,
            facts,
            emergency,
            clock,
            ask_owner=lambda intent: ask and intent.mode is Mode.LIVE,
        )
    )
    engine = Engine(
        EngineParts(
            strategies,
            SavedActions(database),
            orders,
            LedgerTrades(portfolio),
            portfolio,
            facts,
            EmergencyState(emergency),
            OrderPlanner(SizingService(), facts, settings.order_limits, settings.risk_limits),
            calendar,
            clock,
            max_price_age,
            LiveList(livedata),
            slippage,
        )
    )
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
        risk=risk,
        instruments=instruments,
        calendar=calendar,
        market_events=market_events,
        history=history,
        downloads=Downloads(
            database,
            clock,
            instruments,
            history,
            {SAMPLE: made_up, "alpaca": alpaca, "ibkr": IbkrHistory(gateway, calendar, clock)},
        ),
        max_price_age=max_price_age,
        livedata=livedata,
        costs=costs,
        slippage=slippage,
        price_source=live_prices[live_source],
        price_login={"ibkr": ibkr_login, "alpaca": login}.get(live_source),
        samples=samples,
        sample_options=SampleOptions(made_up, instruments, volatility, options_analytics, calendar, clock),
        gateway=gateway,
        http=http,
        parameters=ParameterService(database, clock),
        volatility=volatility,
        indicators=indicators,
        options_analytics=options_analytics,
        scanner=ScannerService(database, clock, bars, indicators, measures),
        measures=measures,
        strategy_events=strategy_events,
        strategies=strategies,
        backtests=backtests,
        validations=validations,
        plans=PlanService(
            SavedPlans(database),
            PlanReturns(history, instruments, strategies, backtests),
            clock,
            owners_limits(
                float(whole.max_position),
                float(whole.max_total_exposure),
                float(whole.max_loss_in_10_percent_move),
            ),
        ),
        optimizations=OptimizeService(
            OptimizeParts(
                SavedOptimizations(database), subjects, subjects, trials, finals, clock, version, limits
            )
        ),
        portfolio=portfolio,
        performance=PerformanceService(
            database, clock, calendar, portfolio, instruments, MinutePrices(livedata, clock)
        ),
        daily=daily,
        brokers=brokers,
        orders=orders,
        engine=engine,
        emergency=emergency,
        features=features,
        model_parts=model_parts,
        models=ModelService(model_parts, saved_models),
        model_watch=ModelWatch(model_parts, saved_models),
        notifications=notifications,
        operations=OperationsService(database, clock, bus, notifications, health),
    )
