"""Results. None always means that the number cannot be known, never zero."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from uuid import UUID


class Strength(StrEnum):
    """How much the numbers can show. Even the best answer is not a proof."""

    NONE = "none"
    WEAK = "weak"
    ENOUGH_FOR_TESTS = "enough_for_tests"
    """Enough for the validation tests (T071). They decide, not this number."""


@dataclass(frozen=True, slots=True)
class Evidence:
    strength: Strength
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DayValue:
    day: date
    equity: float
    deposits: float
    """All deposits minus withdrawals until then."""


@dataclass(frozen=True, slots=True)
class Drawdown:
    largest: float
    """The largest fall from a highest value, as a part of it: 0.2 is 20%."""
    now: float
    longest_days: int
    """The most days in a row below an earlier highest value."""


@dataclass(frozen=True, slots=True)
class Metrics:
    first_day: date | None
    last_day: date | None
    days: int
    """Days with a return."""
    total_return: float | None
    yearly_return: float | None
    yearly_volatility: float | None
    sharpe: float | None
    sharpe_range: tuple[float, float] | None
    """The true value is probably in here (95%), if the days do not depend on each other."""
    sortino: float | None
    drawdown: Drawdown | None
    value_at_risk: float | None
    """On the worst 5% of the days the loss was at least this part of the account."""
    expected_shortfall: float | None
    """The average loss on those days."""
    risk_free: float
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class Excursion:
    """The best and worst result while the trade was open, in dollars."""

    best: Decimal
    worst: Decimal
    prices: int
    """How many moments were looked at. Without prices for a time, that time is missing here."""


@dataclass(frozen=True, slots=True)
class Moment:
    """What a trade held after a change, and all money it brought or took until then."""

    at: datetime
    held: Mapping[UUID, Decimal]
    money: Decimal


@dataclass(slots=True)
class Trade:
    """From the first fill until nothing is held. Adjustments and assignments belong to it."""

    id: UUID
    """The first change in the ledger."""
    strategy_version_id: UUID | None
    entry_id: UUID | None
    opened_at: datetime
    closed_at: datetime | None = None
    last_number: int = 0
    held: dict[UUID, Decimal] = field(default_factory=dict)
    money: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)
    dividends: Decimal = Decimal(0)
    instruments: set[UUID] = field(default_factory=set)
    moments: list[Moment] = field(default_factory=list)

    @property
    def result(self) -> Decimal | None:
        """After all fees. Known only when it is closed."""
        return self.money if self.closed_at else None


@dataclass(frozen=True, slots=True)
class TradeStats:
    trades: int
    open_trades: int
    wins: int
    losses: int
    win_rate: float | None
    win_rate_range: tuple[float, float] | None
    average_win: Decimal | None
    average_loss: Decimal | None
    """Below zero."""
    expectancy: Decimal | None
    """The average result of a trade."""
    expectancy_range: tuple[float, float] | None
    t_statistic: float | None
    profit_factor: float | None
    """All wins divided by all losses. None without a loss."""
    largest_win: Decimal | None
    largest_loss: Decimal | None
    longest_losing_streak: int
    average_time: timedelta | None
    result: Decimal
    fees: Decimal
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class Part:
    """What one strategy brought. All parts and `other` together are the profit of the account."""

    strategy_version_id: UUID | None
    closed_profit: Decimal
    open_profit: Decimal | None
    dividends: Decimal
    fees: Decimal
    corrections: Decimal

    @property
    def total(self) -> Decimal | None:
        if self.open_profit is None:
            return None
        return self.closed_profit + self.open_profit + self.dividends - self.fees + self.corrections


@dataclass(frozen=True, slots=True)
class Split:
    parts: tuple[Part, ...]
    interest: Decimal
    account_fees: Decimal
    account_corrections: Decimal
    before_costs: Decimal | None
    """The profit if there were no fees and no interest."""
    total: Decimal | None


@dataclass(frozen=True, slots=True)
class GreekPoint:
    """One underlying and the options on it at one moment. The Greeks are those of the whole position."""

    at: datetime
    price: float
    volatility: float
    """Implied, for one year: 0.2 is 20%."""
    value: float
    delta: float
    gamma: float
    vega: float
    """For a change of the volatility by 1.00."""
    theta: float
    """For one year."""


@dataclass(frozen=True, slots=True)
class GreekSplit:
    delta: float
    gamma: float
    vega: float
    theta: float
    rest: float
    """What the four do not explain. A large rest means that the others are not to be trusted."""


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    trade: Trade
    excursion: Excursion | None


@dataclass(frozen=True, slots=True)
class Report:
    account_id: UUID
    as_of: datetime
    metrics: Metrics
    trades: TradeStats
    split: Split
