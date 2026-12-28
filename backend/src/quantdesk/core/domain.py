"""Records shared by every module. Each one checks itself and cannot be changed."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from quantdesk.core.errors import InputError


class InvalidRecordError(InputError, ValueError):
    """A record has a missing, impossible or inexact value."""


class Mode(StrEnum):
    BACKTEST = "backtest"
    PAPER = "paper"
    LIVE = "live"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class Permission(StrEnum):
    """What a web route needs. A route that names none is always refused."""

    PUBLIC = "public"
    SIGNED_IN = "signed_in"
    VIEW = "view"
    TRADE = "trade"
    RESEARCH = "research"
    CHANGE_LIMITS = "change_limits"
    MANAGE_BROKERS = "manage_brokers"
    MANAGE_USERS = "manage_users"
    MANAGE_SYSTEM = "manage_system"
    READ_AUDIT = "read_audit"


@dataclass(frozen=True, slots=True)
class Principal:
    """The person who makes a request."""

    user_id: UUID
    session_id: UUID
    name: str
    role: str
    permissions: frozenset[Permission]
    confirmed_at: datetime
    """When the second factor was last checked."""


def requires[F: Callable[..., object]](permission: Permission) -> Callable[[F], F]:
    """Mark a web route. The API process checks the mark before the route runs."""

    def mark(route: F) -> F:
        route.__dict__["permission"] = permission
        return route

    return mark


class Purpose(StrEnum):
    ENTRY = "entry"
    ADJUSTMENT = "adjustment"
    EXIT = "exit"
    UNIVERSAL_EXIT = "universal_exit"
    EMERGENCY = "emergency"


class OrderState(StrEnum):
    CREATED = "created"
    RISK_REFUSED = "risk_refused"
    APPROVED = "approved"
    WAITING_FOR_OWNER = "waiting_for_owner"
    DECLINED = "declined"
    SUBMITTING = "submitting"
    UNKNOWN = "unknown"
    NOT_RECEIVED = "not_received"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    PARTLY_FILLED = "partly_filled"
    FILLED = "filled"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidRecordError(message)


def _exact(**values: object) -> None:
    for name, value in values.items():
        _require(isinstance(value, Decimal) and value.is_finite(), f"{name} must be a finite Decimal")


def _exact_or_missing(**values: object) -> None:
    _exact(**{name: value for name, value in values.items() if value is not None})


def _zoned(**values: datetime) -> None:
    for name, value in values.items():
        _require(value.utcoffset() is not None, f"{name} needs a time zone")


def _filled_in(**values: str) -> None:
    for name, value in values.items():
        _require(bool(value), f"{name} is empty")


def _check_legs(legs: tuple["Leg", ...]) -> None:
    _require(bool(legs), "an order needs at least one leg")
    _require(len({leg.instrument_id for leg in legs}) == len(legs), "an instrument appears in two legs")


class Timeframe(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    D1 = "1d"

    @property
    def length(self) -> timedelta | None:
        """None for a day, because a trading day has no fixed length."""
        return _LENGTHS.get(self)


_LENGTHS = {
    Timeframe.M1: timedelta(minutes=1),
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.M30: timedelta(minutes=30),
    Timeframe.H1: timedelta(hours=1),
}


@dataclass(frozen=True, slots=True)
class Session:
    """The regular trading hours of one day. History and live prices build their bars from it."""

    day: date
    opens: datetime
    closes: datetime

    def __post_init__(self) -> None:
        _zoned(opens=self.opens, closes=self.closes)
        _require(self.opens < self.closes, "the market closes before it opens")

    def bar_times(self, timeframe: Timeframe) -> list[tuple[datetime, datetime]]:
        """The first bar starts at the open. The last one ends at the close, so it may be shorter."""
        length = timeframe.length or self.closes - self.opens
        starts = [self.opens]
        while starts[-1] + length < self.closes:
            starts.append(starts[-1] + length)
        return [(start, min(start + length, self.closes)) for start in starts]

    def bar_at(self, moment: datetime, timeframe: Timeframe) -> tuple[datetime, datetime] | None:
        """The bar that a trade at this moment belongs to. None outside regular hours."""
        if not self.opens <= moment < self.closes:
            return None
        length = timeframe.length or self.closes - self.opens
        start = self.opens + (moment - self.opens) // length * length
        return start, min(start + length, self.closes)


class TradingCalendar(Protocol):
    def session(self, day: date) -> Session | None: ...
    def sessions(self, start: datetime, end: datetime) -> list[Session]: ...
    def next_session(self, after: datetime) -> Session: ...
    def is_open(self, moment: datetime) -> bool: ...


@dataclass(frozen=True, slots=True)
class Bar:
    """Prices may be negative, as some futures have been."""

    instrument_id: UUID
    start: datetime
    end: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        _exact(open=self.open, high=self.high, low=self.low, close=self.close, volume=self.volume)
        _zoned(start=self.start, end=self.end, available_at=self.available_at)
        _require(self.start < self.end <= self.available_at, "times are out of order")
        _require(self.high >= max(self.open, self.close, self.low), "high is not the highest price")
        _require(self.low <= min(self.open, self.close), "low is not the lowest price")
        _require(self.volume >= 0, "volume is negative")


@dataclass(frozen=True, slots=True)
class Quote:
    """A missing side is None, never zero."""

    instrument_id: UUID
    bid: Decimal | None
    ask: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None
    quoted_at: datetime
    available_at: datetime

    def __post_init__(self) -> None:
        _exact_or_missing(bid=self.bid, ask=self.ask, bid_size=self.bid_size, ask_size=self.ask_size)
        _zoned(quoted_at=self.quoted_at, available_at=self.available_at)
        _require((self.bid_size or 0) >= 0 and (self.ask_size or 0) >= 0, "size is negative")

    @property
    def is_crossed(self) -> bool:
        return self.bid is not None and self.ask is not None and self.bid > self.ask

    @property
    def middle(self) -> Decimal | None:
        if self.bid is None or self.ask is None or self.is_crossed:
            return None
        return (self.bid + self.ask) / 2


@dataclass(frozen=True, slots=True)
class Signal:
    strategy_version_id: UUID
    instrument_id: UUID
    value: Decimal
    """From -1 to 1; 0 means no view."""
    known_at: datetime
    expires_at: datetime
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        _exact(value=self.value)
        _zoned(known_at=self.known_at, expires_at=self.expires_at)
        _require(-1 <= self.value <= 1, "value must be from -1 to 1")
        _require(self.known_at < self.expires_at, "the signal expires before it is known")


@dataclass(frozen=True, slots=True)
class Leg:
    instrument_id: UUID
    side: Side
    quantity: Decimal
    opens_position: bool

    def __post_init__(self) -> None:
        _exact(quantity=self.quantity)
        _require(self.quantity > 0, "quantity must be above zero")


@dataclass(frozen=True, slots=True)
class OrderIntent:
    intent_id: UUID
    account_id: UUID
    strategy_version_id: UUID
    mode: Mode
    legs: tuple[Leg, ...]
    limit_price: Decimal | None
    """Net price for several legs, so it may be negative. None means no limit."""
    purpose: str
    created_at: datetime
    trace_id: str

    def __post_init__(self) -> None:
        _check_legs(self.legs)
        _exact_or_missing(limit_price=self.limit_price)
        _zoned(created_at=self.created_at)
        _filled_in(trace_id=self.trace_id)
        _require(self.purpose in set(Purpose), "unknown purpose")


@dataclass(frozen=True, slots=True)
class Order:
    client_order_id: str
    intent_id: UUID
    account_id: UUID
    mode: Mode
    legs: tuple[Leg, ...]
    limit_price: Decimal | None
    state: OrderState
    version: int
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        _check_legs(self.legs)
        _exact_or_missing(limit_price=self.limit_price)
        _zoned(created_at=self.created_at, updated_at=self.updated_at)
        _filled_in(client_order_id=self.client_order_id)
        _require(self.version >= 1, "version starts at 1")


@dataclass(frozen=True, slots=True)
class Fill:
    broker_fill_id: str
    client_order_id: str
    instrument_id: UUID
    side: Side
    quantity: Decimal
    price: Decimal
    fees: Decimal | None
    """None until the broker reports them."""
    filled_at: datetime

    def __post_init__(self) -> None:
        _exact(quantity=self.quantity, price=self.price)
        _exact_or_missing(fees=self.fees)
        _zoned(filled_at=self.filled_at)
        _filled_in(broker_fill_id=self.broker_fill_id, client_order_id=self.client_order_id)
        _require(self.quantity > 0, "quantity must be above zero")


@dataclass(frozen=True, slots=True)
class Position:
    """A negative quantity is a short position."""

    account_id: UUID
    instrument_id: UUID
    quantity: Decimal
    average_price: Decimal
    as_of: datetime

    def __post_init__(self) -> None:
        _exact(quantity=self.quantity, average_price=self.average_price)
        _zoned(as_of=self.as_of)
