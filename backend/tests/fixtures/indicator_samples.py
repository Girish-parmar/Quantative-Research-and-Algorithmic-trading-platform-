"""Prices as arrays, for indicator tests."""

import json
from pathlib import Path
from typing import Any

import numpy as np

from quantdesk.indicators.models import Bars

REFERENCE: dict[str, Any] = json.loads(
    Path(__file__).with_name("indicator_reference.json").read_text(encoding="utf-8")
)
DAY = 86_400


def numbers(values: list[float | None]) -> np.ndarray[Any, np.dtype[np.float64]]:
    return np.array([np.nan if value is None else value for value in values], dtype=np.float64)


def reference_bars() -> Bars:
    values = {name: numbers(column) for name, column in REFERENCE["bars"].items()}
    return Bars(time=np.arange(len(values["close"])) * DAY, **values)


def bars_of(closes: list[float], volume: float = 100, seconds: int = DAY) -> Bars:
    close = np.array(closes, dtype=np.float64)
    time = np.arange(len(closes)) * seconds
    return Bars(time, close, close + 1, close - 1, close, np.full(len(closes), float(volume)))
