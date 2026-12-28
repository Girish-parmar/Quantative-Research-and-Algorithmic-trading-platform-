"""Return, volatility, Sharpe, Sortino, drawdown and value at risk from daily account values."""

from collections.abc import Sequence
from itertools import pairwise
from math import ceil, sqrt

import numpy as np

from quantdesk.performance.models import DayValue, Drawdown, Evidence, Metrics, Strength

DAYS = 252
FEWEST_FOR_A_YEAR = 126
"""My choice. A few good days would otherwise become an absurd yearly number."""
FEWEST_FOR_RISK = 100
"""My choice. The worst 5% are then at least five days."""
CERTAIN = 1.96
"""Standard errors on each side for 95%."""
_TINY = 1e-12


def daily_returns(values: Sequence[DayValue]) -> list[float]:
    """Deposits count from the start of the day and withdrawals leave at its end. So neither is a profit."""
    found = []
    for before, now in pairwise(values):
        flow = now.deposits - before.deposits
        capital = before.equity + max(flow, 0.0)
        if capital > 0:
            found.append((now.equity - before.equity - flow) / capital)
    return found


def drawdown(returns: Sequence[float]) -> Drawdown:
    growth = peak = 1.0
    largest = fall = 0.0
    longest = below = 0
    for change in returns:
        growth *= 1 + change
        peak = max(peak, growth)
        fall = 1 - growth / peak
        largest = max(largest, fall)
        below = below + 1 if fall > _TINY else 0
        longest = max(longest, below)
    return Drawdown(largest, fall, longest)


def tail(returns: Sequence[float], percent: int = 5) -> tuple[float, float] | None:
    """Value at risk and expected shortfall from what really happened. A loss is above zero."""
    if len(returns) < FEWEST_FOR_RISK:
        return None
    worst = sorted(returns)[: ceil(len(returns) * percent / 100)]
    return -worst[-1], -sum(worst) / len(worst)


def sharpe_range(daily: float, count: int) -> tuple[float, float]:
    """For one year. The error is from Lo (2002), for days that do not depend on each other."""
    error = sqrt((1 + daily**2 / 2) / count)
    return (daily - CERTAIN * error) * sqrt(DAYS), (daily + CERTAIN * error) * sqrt(DAYS)


def _evidence(count: int, around: tuple[float, float] | None) -> Evidence:
    if not count:
        return Evidence(Strength.NONE, ("There are no daily results yet.",))
    reasons = []
    if count < DAYS:
        reasons.append(f"Only {count} days. A year has {DAYS}.")
    if around is None or around[0] <= 0 <= around[1]:
        reasons.append("The result can be chance: zero is inside the range of the Sharpe ratio.")
    return Evidence(Strength.WEAK if reasons else Strength.ENOUGH_FOR_TESTS, tuple(reasons))


def measure(values: Sequence[DayValue], risk_free: float = 0.0) -> Metrics:
    """`values` has one entry for each trading day, oldest first."""
    returns = daily_returns(values)
    count = len(returns)
    line = np.array(returns, dtype=np.float64)
    extra = line - risk_free / DAYS
    total = float(np.prod(1 + line)) - 1 if count else None
    volatility = float(np.std(line, ddof=1)) if count > 1 else None
    sharpe = sortino = around = None
    if volatility is not None and volatility > _TINY:
        daily = float(np.mean(extra)) / volatility
        sharpe, around = daily * sqrt(DAYS), sharpe_range(daily, count)
    downside = float(np.sqrt(np.mean(np.minimum(extra, 0) ** 2))) if count > 1 else 0.0
    if downside > _TINY:
        sortino = float(np.mean(extra)) / downside * sqrt(DAYS)
    risk = tail(returns)
    long_enough = total is not None and count >= FEWEST_FOR_A_YEAR and total > -1
    return Metrics(
        first_day=values[0].day if values else None,
        last_day=values[-1].day if values else None,
        days=count,
        total_return=total,
        yearly_return=(1 + total) ** (DAYS / count) - 1 if long_enough and total is not None else None,
        yearly_volatility=None if volatility is None else volatility * sqrt(DAYS),
        sharpe=sharpe,
        sharpe_range=around,
        sortino=sortino,
        drawdown=drawdown(returns) if count else None,
        value_at_risk=risk[0] if risk else None,
        expected_shortfall=risk[1] if risk else None,
        risk_free=risk_free,
        evidence=_evidence(count, around),
    )
