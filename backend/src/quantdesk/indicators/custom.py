"""Checks a custom indicator before it is saved, and makes the sample it is tried on."""

import re
from collections.abc import Collection

import numpy as np

from quantdesk.indicators.errors import CustomCodeError, IndicatorError
from quantdesk.indicators.models import COLUMNS, Bars, CustomKind, Draft
from quantdesk.indicators.sandbox import FORMULA_NAMES
from quantdesk.parameters.errors import FormulaError
from quantdesk.parameters.expressions import Formula
from quantdesk.parameters.models import ParameterType, ParameterValue, Space

MAX_TEXT = 20_000
_MAX_WARMUP = 1000
_MAX_OUTPUTS = 10
_NAME = re.compile(r"[a-z][a-z0-9_]{1,39}")
_BARS_A_DAY = 4


def check_draft(draft: Draft, taken: Collection[str]) -> None:
    if not _NAME.fullmatch(draft.name):
        raise IndicatorError("Use a name of 2 to 40 small letters, digits and _.")
    if draft.name in taken:
        raise IndicatorError(f"{draft.name} is the name of a built-in indicator.")
    if not draft.text.strip() or len(draft.text) > MAX_TEXT:
        raise IndicatorError(f"The text needs 1 to {MAX_TEXT} characters.")
    if not 1 <= draft.warmup_bars <= _MAX_WARMUP:
        raise IndicatorError(f"The warm-up is 1 to {_MAX_WARMUP} bars.")
    if draft.kind is CustomKind.FORMULA:
        _check_formula(draft)
        return
    outputs = draft.outputs
    if not 1 <= len(set(outputs)) == len(outputs) <= _MAX_OUTPUTS or not all(map(_NAME.fullmatch, outputs)):
        raise IndicatorError(f"Name 1 to {_MAX_OUTPUTS} different outputs with small letters, digits and _.")


def _check_formula(draft: Draft) -> None:
    if draft.outputs != ("value",):
        raise IndicatorError("A formula has one output, called value.")
    names = {item.name for item in draft.space.definitions}
    if names & FORMULA_NAMES:
        raise IndicatorError(f"These names belong to the prices: {', '.join(sorted(names & FORMULA_NAMES))}.")
    if any(d.type not in (ParameterType.INT, ParameterType.DECIMAL) for d in draft.space.definitions):
        raise IndicatorError("A formula can use only parameters that are numbers.")
    try:
        Formula(draft.text, names | FORMULA_NAMES)
    except FormulaError as error:
        raise CustomCodeError(error.message) from error


def settings_to_try(space: Space) -> list[dict[str, ParameterValue]]:
    """The usual values, the lowest and the highest, and every choice."""
    usual = space.check({})
    tries = [usual]
    for item in space.definitions:
        others = {
            ParameterType.CHOICE: item.choices,
            ParameterType.SWITCH: (True, False),
        }.get(item.type, (item.min, item.max))
        for value in others:
            if value is not None and _allowed(space, item.name, value):
                tries.append(usual | {item.name: value})
    return [values for index, values in enumerate(tries) if values not in tries[:index]]


def _allowed(space: Space, name: str, value: ParameterValue) -> bool:
    """The highest value may lie between two steps."""
    definition = next(item for item in space.definitions if item.name == name)
    if definition.type in (ParameterType.CHOICE, ParameterType.SWITCH):
        return True
    low, step = definition.min or 0, definition.step or 1
    return (value - low) % step == 0  # type: ignore[operator]


def sample_bars(count: int) -> Bars:
    """Made-up prices, always the same. Several bars a day, so that a cheat within one day shows too."""
    random = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(random.normal(0, 0.01, count)))
    opened = np.concatenate(([100.0], close[:-1]))[:count]
    high = np.maximum(opened, close) * (1 + random.uniform(0, 0.01, count))
    low = np.minimum(opened, close) * (1 - random.uniform(0, 0.01, count))
    index = np.arange(count)
    time = (index // _BARS_A_DAY * 24 + 14 + index % _BARS_A_DAY) * 3600.0
    columns = {
        "time": time,
        "open": opened,
        "high": high,
        "low": low,
        "close": close,
        "volume": random.integers(1_000, 9_000, count).astype(np.float64),
    }
    return Bars(*(columns[name] for name in COLUMNS))
