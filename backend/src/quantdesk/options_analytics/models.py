"""Open interest as it was reported, and the readings made from it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantdesk.instruments.models import Right
from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.options_analytics.rotation import PastCases, Zone
from quantdesk.options_analytics.seasonality import Pattern
from quantdesk.volatility.models import Measure


@dataclass(frozen=True, slots=True)
class ContractDay:
    """A number that was not reported is None, never zero."""

    option_id: UUID
    open_interest: int | None
    volume: int | None

    def __post_init__(self) -> None:
        if min(self.open_interest or 0, self.volume or 0) < 0:
            raise AnalyticsError("Open interest and volume cannot be below zero.")


@dataclass(frozen=True, slots=True)
class OpenInterestDay:
    """All contracts of one underlying for one trading day. It is published after that day."""

    underlying_id: UUID
    day: date
    available_at: datetime
    source: str
    contracts: tuple[ContractDay, ...]

    def __post_init__(self) -> None:
        if self.available_at.utcoffset() is None or not self.source.strip():
            raise AnalyticsError("The time needs a time zone, and the source a name.")
        ids = [contract.option_id for contract in self.contracts]
        if not ids or len(set(ids)) != len(ids):
            raise AnalyticsError("Send at least one contract, and each one once.")


@dataclass(frozen=True, slots=True)
class DayTotals:
    """One stored day in short. The ratios need these for a whole year."""

    day: date
    available_at: datetime
    source: str
    call_volume: int | None
    put_volume: int | None
    ratio_interest: float | None
    ratio_volume: float | None
    ratio_modified: float | None
    problems: Mapping[str, str]
    """Why a ratio has no value."""


@dataclass(frozen=True, slots=True)
class Choices:
    """Starting guesses from the specification. Testing other values counts as another trial."""

    price_share: float = 0.3
    interest_change: float = 0.03
    volume_days: int = 20
    fewest_checks: int = 3
    unknown_share: float = 0.10
    """At most this share of the open interest may be without a quote or a number."""
    fewest_calls: int = 1000
    min_days: int = 7
    max_days: int = 60
    unwinding: float = 0.10
    ignored_days: int = 2
    roll_share: float = 0.8


class BuildUp(StrEnum):
    LONG_BUILD_UP = "Long build-up"
    SHORT_BUILD_UP = "Short build-up"
    SHORT_COVERING = "Short covering"
    LONG_UNWINDING = "Long unwinding"
    NONE = "No clear build-up"


@dataclass(frozen=True, slots=True)
class Position:
    """One contract of one side on two days in a row. Expired contracts are already removed."""

    expiry: date
    strike: Decimal
    multiplier: Decimal
    before: int | None
    now: int | None
    delta_before: float | None
    volume: int | None


@dataclass(frozen=True, slots=True)
class Holding:
    """One contract on one day."""

    expiry: date
    strike: Decimal
    right: Right
    multiplier: Decimal
    open_interest: int | None
    volume: int | None
    delta: float | None


class Trigger(StrEnum):
    CEILING_WEAKENING = "A possible ceiling is weakening"
    FLOOR_WEAKENING = "A possible floor is weakening"
    BOTH_SIDES = "Both sides unwind"
    ROLL = "A roll to the next expiry"
    NONE = "No trigger"


@dataclass(frozen=True, slots=True)
class OptionsReport:
    underlying_id: UUID
    calls: Measure
    puts: Measure
    ratio_interest: Measure
    ratio_volume: Measure
    ratio_modified: Measure
    trigger: Measure
    combined: Measure
    overlap: Mapping[str, float | None] = field(default_factory=dict)
    """How closely the ratios move together, from -1 to 1. They share the same open interest."""

    @property
    def measures(self) -> tuple[Measure, ...]:
        ratios = (self.ratio_interest, self.ratio_volume, self.ratio_modified)
        return self.calls, self.puts, *ratios, self.trigger, self.combined


@dataclass(frozen=True, slots=True)
class SeasonalityReport:
    instrument_id: UUID
    next_day: date
    """The trading day that `today` is about."""
    first_day: date | None
    today: Measure
    patterns: tuple[Pattern, ...]


@dataclass(frozen=True, slots=True)
class RotationPoint:
    day: date
    ratio: float
    momentum: float
    zone: Zone


@dataclass(frozen=True, slots=True)
class RotationReport:
    instrument_id: UUID
    benchmark_id: UUID
    measure: Measure
    trail: tuple[RotationPoint, ...] = ()
    """The last closes, the newest last."""
    past: PastCases | None = None
