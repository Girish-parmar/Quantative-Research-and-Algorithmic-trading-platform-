"""Option quotes of one day, and what is worked out from them."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from uuid import UUID

from quantdesk.volatility.errors import VolatilityError
from quantdesk.volatility.forecast import Comparison
from quantdesk.volatility.percentile import Place


@dataclass(frozen=True, slots=True)
class OptionQuote:
    option_id: UUID
    bid: Decimal | None
    ask: Decimal | None


@dataclass(frozen=True, slots=True)
class QuoteDay:
    """All option quotes of one underlying at one moment, usually near the close."""

    underlying_id: UUID
    quoted_at: datetime
    available_at: datetime
    underlying_price: Decimal
    rate: float
    """Interest for one year: 0.04 is 4%."""
    dividend_yield: float
    source: str
    quotes: tuple[OptionQuote, ...]

    def __post_init__(self) -> None:
        if self.quoted_at.utcoffset() is None or self.available_at.utcoffset() is None:
            raise VolatilityError("Every time needs a time zone.")
        if self.available_at < self.quoted_at:
            raise VolatilityError("Quotes cannot be known before they were made.")
        if not self.underlying_price.is_finite() or self.underlying_price <= 0:
            raise VolatilityError("The price of the underlying is missing.")
        for name, value in (("interest rate", self.rate), ("dividend yield", self.dividend_yield)):
            if not isfinite(value) or not -0.05 <= value <= 0.5:
                raise VolatilityError(f"The {name} must be from -0.05 to 0.5. 4% is written as 0.04.")
        if not self.source.strip():
            raise VolatilityError("The source is missing.")


@dataclass(frozen=True, slots=True)
class ContractVolatility:
    option_id: UUID
    bid: Decimal | None
    ask: Decimal | None
    implied_volatility: float | None
    delta: float | None
    problem: str
    """Why there is no value. Empty when there is one."""


@dataclass(frozen=True, slots=True)
class DayVolatility:
    """One stored day. A correction is a new one with a later `available_at`."""

    underlying_id: UUID
    day: date
    quoted_at: datetime
    available_at: datetime
    underlying_price: Decimal
    rate: float
    dividend_yield: float
    source: str
    implied_volatility: float | None
    """At the money, for the next 30 days."""
    problem: str
    contracts: tuple[ContractVolatility, ...]


@dataclass(frozen=True, slots=True)
class Level:
    """The 30-day implied volatility of one day."""

    value: float | None
    available_at: datetime
    source: str


class Quality(StrEnum):
    GOOD = "good"
    LATE = "late"
    """From the day before the last finished one. Usable, and shown as delayed."""
    NONE = "none"


type Detail = float | int | str | None


@dataclass(frozen=True, slots=True)
class Measure:
    """The shape of every analytics result. Signals are for research only."""

    name: str
    value: float | None
    signal: float | None
    """From -1 to 1. 0 is no view, and None means that it could not be worked out."""
    as_of: datetime
    available_at: datetime | None
    source: str
    sample_size: int
    quality: Quality
    data_day: date | None = None
    reason: str = ""
    details: Mapping[str, Detail] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.signal is not None and not -1 <= self.signal <= 1:
            raise ValueError(f"{self.name}: the signal {self.signal} is outside -1 to 1")
        if self.available_at is not None and self.available_at > self.as_of:
            raise ValueError(f"{self.name}: it uses data that was not known yet")

    @property
    def delayed(self) -> bool:
        return self.quality is not Quality.GOOD

    @classmethod
    def missing(cls, name: str, as_of: datetime, reason: str, source: str = "") -> "Measure":
        return cls(name, None, None, as_of, None, source, 0, Quality.NONE, reason=reason)


@dataclass(frozen=True, slots=True)
class Choices:
    """Starting guesses from the specification. Testing other values counts as another trial."""

    high: float = 0.70
    low: float = 0.30
    change: float = 1.0
    window: int = 20
    horizon: int = 21


class Reading(StrEnum):
    EXPENSIVE_COOLING = "Options are expensive and cooling"
    EXPENSIVE_RISING = "Expensive but getting riskier"
    CHEAP_WAKING = "Options are cheap and waking up"
    QUIET = "Quiet"
    NONE = "Nothing special"
    EVENT_PASSED = "Event passed"
    EVENT_UNKNOWN = "It fell, but earnings dates are unknown"


def read_risk(
    percentile: float, change: float, earnings: bool | None, choices: Choices
) -> tuple[Reading, float | None]:
    """The table of the specification. `earnings` tells if there were any during the change."""
    falling, rising = change < -choices.change, change > choices.change
    high, low = percentile > choices.high, percentile < choices.low
    if falling and earnings is not False:
        return (Reading.EVENT_PASSED if earnings else Reading.EVENT_UNKNOWN), None
    if high and falling:
        return Reading.EXPENSIVE_COOLING, -1.0
    if high and rising:
        return Reading.EXPENSIVE_RISING, 0.0
    if low and rising:
        return Reading.CHEAP_WAKING, 1.0
    if low and falling:
        return Reading.QUIET, 0.0
    return Reading.NONE, 0.0


@dataclass(frozen=True, slots=True)
class VolatilityReport:
    underlying_id: UUID
    implied: Measure
    change: Measure
    historical: Measure
    forecast: Measure
    risk_premium: Measure
    place: Place | None
    """Where today's implied volatility lies in its own past year."""
    rivals: Comparison

    @property
    def measures(self) -> tuple[Measure, ...]:
        return self.implied, self.change, self.historical, self.forecast, self.risk_premium
