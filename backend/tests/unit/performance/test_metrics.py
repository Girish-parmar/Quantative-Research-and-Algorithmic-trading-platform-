"""Metrics against numbers worked out by hand."""

import tomllib
from datetime import date, timedelta
from math import sqrt
from pathlib import Path
from statistics import mean, stdev
from typing import Any

import pytest

from quantdesk.performance.metrics import daily_returns, drawdown, measure, sharpe_range, tail
from quantdesk.performance.models import DayValue, Strength
from quantdesk.performance.trades import FEWEST_T, FEWEST_TRADES

FIRST = date(2025, 1, 2)
near = pytest.approx


def values(*found: Any) -> Any:
    """Whole numbers and decimals may be compared."""
    return found


def days(*equity: float, deposits: list[float] | None = None) -> list[DayValue]:
    money = deposits or [equity[0]] * len(equity)
    return [
        DayValue(FIRST + timedelta(days=n), e, d) for n, (e, d) in enumerate(zip(equity, money, strict=True))
    ]


def test_returns_by_hand() -> None:
    assert daily_returns(days(100, 110, 99)) == near([0.1, -0.1])
    assert daily_returns(days(100)) == daily_returns([]) == []


def test_a_deposit_or_withdrawal_is_not_a_profit() -> None:
    assert daily_returns(days(100, 200, 100, deposits=[100, 200, 100])) == [0, 0]
    # 100 grows by 5 and 100 comes in: 5 on 200. Then 50 leaves and 41 is lost: 41 on 205
    assert daily_returns(days(100, 205, 114, deposits=[100, 200, 150])) == near([5 / 200, -41 / 205])
    assert daily_returns(days(0, 100, 110, deposits=[0, 100, 100])) == near([0, 0.1])
    assert daily_returns(days(0, 0)) == []


def test_all_numbers_by_hand() -> None:
    """Returns 1%, -2%, 3% and 0%: the average is 0.5%."""
    returns = [0.01, -0.02, 0.03, 0.0]
    line = [100.0]
    for change in returns:
        line.append(line[-1] * (1 + change))
    found = measure(days(*line), risk_free=0.0252)  # 0.01% a day
    extra = [r - 0.0001 for r in returns]
    assert found.total_return == near(1.01 * 0.98 * 1.03 - 1)
    assert (
        found.yearly_volatility == near(stdev(returns) * sqrt(252)) == near(0.0208167 * sqrt(252), rel=1e-5)
    )
    assert found.sharpe == near(mean(extra) / stdev(returns) * sqrt(252))
    down = sqrt((0.0201**2 + 0.0001**2) / 4)
    assert found.sortino == near(0.0049 / down * sqrt(252))
    assert (found.yearly_return, found.value_at_risk, found.days) == (None, None, 4)
    assert (found.first_day, found.last_day) == (FIRST, FIRST + timedelta(days=4))


def test_drawdown_by_hand() -> None:
    """100, 120, 90, 108, 126, 113.4"""
    found = drawdown([0.2, -0.25, 0.2, 126 / 108 - 1, -0.1])
    assert values(found.largest, found.now, found.longest_days) == (near(0.25), near(0.1), 2)
    assert drawdown([-0.5, 0.5]).largest == near(0.5)  # the start is also a highest value
    steady = drawdown([0.01] * 3)
    assert (steady.largest, steady.now, steady.longest_days) == (0, 0, 0)


def test_value_at_risk_by_hand() -> None:
    """100 days with losses of 1% to 100%: the worst five are 96% to 100%."""
    assert tail([-n / 100 for n in range(1, 101)]) == near((0.96, 0.98))
    assert tail([-0.01] * 99) is None
    assert tail([0.02] * 100) == near((-0.02, -0.02))


def test_the_range_of_the_sharpe_ratio() -> None:
    low, high = sharpe_range(0.1, 400)
    error = sqrt(1.005 / 400)
    assert (low, high) == near(((0.1 - 1.96 * error) * sqrt(252), (0.1 + 1.96 * error) * sqrt(252)))


def test_little_is_called_weak_and_much_is_not_called_proof() -> None:
    assert measure([]).evidence.strength is Strength.NONE
    few = measure(days(100, 101, 103, 104))
    assert few.evidence.strength is Strength.WEAK
    assert "Only 3 days" in few.evidence.reasons[0]
    line = [100.0]
    for n in range(300):
        line.append(line[-1] * (1.004 if n % 3 else 0.996))
    long = measure(days(*line))
    assert (long.evidence.strength, long.evidence.reasons) == (Strength.ENOUGH_FOR_TESTS, ())
    assert long.yearly_return == near((line[-1] / 100) ** (252 / 300) - 1)
    chance = measure(days(*[100 + n % 2 for n in range(300)]))
    assert "chance" in chance.evidence.reasons[0]


def test_what_cannot_be_known_stays_unknown() -> None:
    flat = measure(days(100, 100, 100))
    assert (flat.sharpe, flat.sortino, flat.total_return) == (None, None, 0)
    only_up = measure(days(100, 101, 103))
    assert only_up.sortino is None
    ruined = measure(days(*([100.0] * 200), 0.0))
    assert (ruined.total_return, ruined.yearly_return) == (-1, None)
    empty = measure([])
    assert (empty.drawdown, empty.total_return, empty.first_day) == (None, None, None)


def test_the_marks_are_those_of_the_owner() -> None:
    gates = tomllib.loads((Path(__file__).resolve().parents[4] / "config/gates.toml").read_text())
    marks = gates["validation"]
    assert (marks["min_closed_trades"], marks["min_t_statistic"]) == (FEWEST_TRADES, FEWEST_T)
