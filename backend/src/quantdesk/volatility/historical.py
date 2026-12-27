"""What volatility was. Each value uses the last `period` days and is given for one year."""

from math import log

import numpy as np

from quantdesk.indicators.models import Array, Bars

TRADING_DAYS = 252


def _logs(bars: Bars) -> tuple[Array, ...]:
    """Natural logarithms. A price of zero or less has none."""
    columns = (bars.open, bars.high, bars.low, bars.close)
    return tuple(np.log(np.where(column > 0, column, np.nan)) for column in columns)


def _before(values: Array) -> Array:
    return np.concatenate(([np.nan], values[:-1]))[: len(values)]


def _over(values: Array, period: int, *, spread: bool) -> Array:
    """The average, or the variance, of the last `period` values. A missing value makes it missing."""
    result = np.full(len(values), np.nan)
    if len(values) >= period:
        windows = np.lib.stride_tricks.sliding_window_view(values, period)
        result[period - 1 :] = windows.var(axis=1, ddof=1) if spread else windows.mean(axis=1)
    return result


def _yearly(daily_variance: Array) -> Array:
    return np.sqrt(TRADING_DAYS * daily_variance)


def close_to_close(bars: Bars, period: int) -> Array:
    close = _logs(bars)[3]
    return _yearly(_over(close - _before(close), period, spread=True))


def parkinson(bars: Bars, period: int) -> Array:
    """Uses high and low. It does not see moves between the close and the next open."""
    _, high, low, _ = _logs(bars)
    return _yearly(_over((high - low) ** 2, period, spread=False) / (4 * log(2)))


def yang_zhang(bars: Bars, period: int) -> Array:
    """Uses all four prices, and includes the moves overnight."""
    opened, high, low, close = _logs(bars)
    overnight = _over(opened - _before(close), period, spread=True)
    day = _over(close - opened, period, spread=True)
    inside = (high - close) * (high - opened) + (low - close) * (low - opened)
    share = 0.34 / (1.34 + (period + 1) / (period - 1))
    return _yearly(overnight + share * day + (1 - share) * _over(inside, period, spread=False))


def daily_variances(bars: Bars) -> Array:
    """The variance of each single day: the overnight move, and the range of the day (Parkinson)."""
    opened, high, low, close = _logs(bars)
    return (opened - _before(close)) ** 2 + (high - low) ** 2 / (4 * log(2))


def daily_returns(bars: Bars) -> Array:
    close = _logs(bars)[3]
    return close - _before(close)
