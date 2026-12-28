"""A wish for a search, and everything that it tried."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from quantdesk.backtest.models import Asked, Setup
from quantdesk.optimize.search import Method
from quantdesk.optimize.sensitivity import Influence, Steadiness
from quantdesk.validation.statistics import Overfitting


@dataclass(frozen=True, slots=True)
class Wish:
    setup: Setup
    """The days, the costs, and the values of all parameters that are not searched."""
    method: Method
    names: tuple[str, ...]
    """The parameters that are searched."""
    count: int
    """The most attempts."""
    seed: int = 1
    """The same number gives the same search again."""


@dataclass(frozen=True, slots=True)
class Attempt:
    values: Mapping[str, object]
    score: float | None
    """The Sharpe ratio for one day, after costs. None if it failed or had too few trades."""
    total_return: float | None = None
    largest_fall: float | None = None
    trades: int = 0
    costs: Decimal = Decimal(0)
    """Fees, spread, size effect and borrowing."""
    problem: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    """The best setting of the days before, on the days that followed."""

    first_day: date
    last_day: date
    values: Mapping[str, object]
    score_before: float
    total_return: float
    """On these days."""


@dataclass(frozen=True, slots=True)
class Walk:
    steps: tuple[Step, ...]
    score: float
    """Of all these days in a row. It is what the search would really have found, without the costs of a
    change from one setting to the next."""
    total_return: float


@dataclass(frozen=True, slots=True)
class Report:
    attempts: tuple[Attempt, ...]
    """In the order in which they were tried, also failed ones."""
    best: int | None
    """Its place in the attempts."""
    trials: int
    """All attempts with this strategy until now, in all searches, tests and checks."""
    deflated: float | None
    """How sure it is that the best one is better than the luckiest of so many attempts without an edge."""
    overfitting: Overfitting | None
    steadiness: Steadiness | None
    influence: tuple[Influence, ...]
    walk: Walk | None
    data: Mapping[str, str]
    notes: tuple[str, ...]


Optimization = Asked[Wish, Report]
