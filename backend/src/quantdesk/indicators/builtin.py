"""The usual indicators. The first values and the smoothing follow TA-Lib, which is widely used."""

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from quantdesk.indicators.models import Array, Bars, Indicator, Parameters, Values
from quantdesk.parameters.models import Definition, ParameterType, Space

_DAY = 86_400


def _empty(length: int) -> Array:
    return np.full(length, np.nan)


def _windows(values: Array, period: int) -> Array:
    return np.lib.stride_tricks.sliding_window_view(values, period)


def rolling(values: Array, period: int, function: Callable[..., Array]) -> Array:
    """`function` of the last `period` values. No value until there are enough."""
    result = _empty(len(values))
    if len(values) >= period:
        result[period - 1 :] = function(_windows(values, period), axis=1)
    return result


def _smooth(values: Array, first: float, start: int, weight: float) -> Array:
    """Each value moves a part of the way (`weight`) from the last result to the new number."""
    result = _empty(len(values))
    result[start] = last = first
    for index, value in enumerate(values[start + 1 :].tolist(), start + 1):
        last += weight * (value - last)
        result[index] = last
    return result


def _wilder(values: Array, period: int) -> Array:
    """Wilder's average. `values[0]` compares with a bar that does not exist, so it is left out."""
    if len(values) <= period:
        return _empty(len(values))
    return _smooth(values, float(values[1 : period + 1].mean()), period, 1 / period)


def _changes(values: Array) -> Array:
    return np.diff(values, prepend=np.nan)


def true_range(bars: Bars) -> Array:
    before = np.roll(bars.close, 1)
    spans = (bars.high - bars.low, np.abs(bars.high - before), np.abs(bars.low - before))
    result: Array = np.max(np.stack(spans), axis=0)
    result[:1] = np.nan
    return result


def _sma(bars: Bars, parameters: Parameters) -> Values:
    return {"value": rolling(bars.close, int(parameters["period"]), np.mean)}


def _ema(bars: Bars, parameters: Parameters) -> Values:
    period = int(parameters["period"])
    if len(bars) < period:
        return {"value": _empty(len(bars))}
    first = float(bars.close[:period].mean())
    return {"value": _smooth(bars.close, first, period - 1, 2 / (period + 1))}


def _rsi(bars: Bars, parameters: Parameters) -> Values:
    period, change = int(parameters["period"]), _changes(bars.close)
    up = _wilder(np.maximum(change, 0), period)
    down = _wilder(np.maximum(-change, 0), period)
    return {"value": 100 * up / (up + down)}  # a price that never moved has no value


def _atr(bars: Bars, parameters: Parameters) -> Values:
    return {"value": _wilder(true_range(bars), int(parameters["period"]))}


def _vwap(bars: Bars, parameters: Parameters) -> Values:
    """Starts again each day. US trading days never cross midnight in UTC."""
    if not len(bars):
        return {"value": _empty(0)}
    day = np.asarray(bars.time // _DAY)
    starts = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    typical = (bars.high + bars.low + bars.close) / 3
    parts = [
        np.cumsum(value) / np.cumsum(volume)
        for value, volume in zip(
            np.split(typical * bars.volume, starts[1:]), np.split(bars.volume, starts[1:]), strict=True
        )
    ]
    return {"value": np.concatenate(parts)}


def _bollinger(bars: Bars, parameters: Parameters) -> Values:
    period = int(parameters["period"])
    middle = rolling(bars.close, period, np.mean)
    distance = float(parameters["width"]) * rolling(bars.close, period, np.std)
    return {"middle": middle, "upper": middle + distance, "lower": middle - distance}


def _sum_smoothed(values: Array, period: int) -> Array:
    """Wilder's running sum, as TA-Lib starts it: the first sum has one bar less."""
    result = _empty(len(values))
    if len(values) <= period:
        return result
    total = float(values[1:period].sum())
    for index, value in enumerate(values[period:].tolist(), period):
        total += value - total / period
        result[index] = total
    return result


def _adx(bars: Bars, parameters: Parameters) -> Values:
    period = int(parameters["period"])
    up, down = _changes(bars.high), -_changes(bars.low)
    rise = np.where((up > down) & (up > 0), up, 0.0)
    fall = np.where((down > up) & (down > 0), down, 0.0)
    span = _sum_smoothed(true_range(bars), period)
    plus = 100 * _sum_smoothed(rise, period) / span
    minus = 100 * _sum_smoothed(fall, period) / span
    strength = 100 * np.abs(plus - minus) / (plus + minus)
    # A bar without any direction counts as no strength, once the lines have begun.
    strength[period:] = np.nan_to_num(strength[period:])
    value = _empty(len(bars))
    if len(bars) >= 2 * period:
        first = float(strength[period : 2 * period].mean())
        value = _smooth(strength, first, 2 * period - 1, 1 / period)
    return {"value": value, "plus": plus, "minus": minus}


@dataclass(frozen=True, slots=True)
class _BuiltIn:
    name: str
    title: str
    warmup_bars: int
    run: Callable[[Bars, Parameters], Values]
    space: Space
    outputs: tuple[str, ...] = ("value",)
    version: str = field(default="1")

    def compute(self, bars: Bars, parameters: Parameters) -> Values:
        return self.run(bars, parameters)


_LONGEST = 400


def _period(default: int) -> Definition:
    return Definition("period", ParameterType.INT, default, min=2, max=_LONGEST, step=1)


_WIDTH = Definition("width", ParameterType.DECIMAL, "2", min="0.1", max="5", step="0.1")  # type: ignore[arg-type]

BUILT_IN: tuple[Indicator, ...] = (
    _BuiltIn("sma", "Simple moving average", _LONGEST, _sma, Space((_period(20),))),
    _BuiltIn("ema", "Exponential moving average", _LONGEST, _ema, Space((_period(20),))),
    _BuiltIn("rsi", "Relative strength index", _LONGEST + 1, _rsi, Space((_period(14),))),
    _BuiltIn("atr", "Average true range", _LONGEST + 1, _atr, Space((_period(14),))),
    _BuiltIn("vwap", "Volume-weighted average price of the day", 1, _vwap, Space(())),
    _BuiltIn(
        "bollinger",
        "Bollinger bands",
        _LONGEST,
        _bollinger,
        Space((_period(20), _WIDTH)),
        ("middle", "upper", "lower"),
    ),
    _BuiltIn(
        "adx",
        "Average directional index",
        2 * _LONGEST,
        _adx,
        Space((_period(14),)),
        ("value", "plus", "minus"),
    ),
)
