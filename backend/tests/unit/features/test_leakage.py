from datetime import UTC, datetime, timedelta
from uuid import UUID

import numpy as np

from quantdesk.features.leakage import find_leaks, too_good
from quantdesk.features.models import FeatureTable
from quantdesk.indicators.models import Array

START = datetime(2024, 1, 1, tzinfo=UTC)
KNOWN = tuple(START + timedelta(days=day) for day in range(200))
PRICES = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.01, 200)))
ID = UUID(int=1)


def honest(prices: Array) -> Array:
    return np.maximum.accumulate(prices)


def tomorrow(prices: Array) -> Array:
    return np.append(prices[1:], np.nan)


def whole_average(prices: Array) -> Array:
    return prices / prices.mean()


def last_ten_changed(prices: Array) -> Array:
    """Only the newest values are different, as with a filter that looks both ways."""
    result = prices.copy()
    result[-10:] = prices[-1]
    return result


async def build(as_of: datetime) -> FeatureTable:
    count = sum(moment <= as_of for moment in KNOWN)
    parts = [function(PRICES[:count]) for function in (honest, tomorrow, whole_average, last_ten_changed)]
    names = ("honest", "tomorrow", "whole_average", "last_ten_changed")
    return FeatureTable(ID, as_of, KNOWN[:count], names, np.stack(parts, axis=1), "")


async def test_features_that_use_the_future_are_named() -> None:
    leaks = await find_leaks(build, await build(KNOWN[-1]))
    assert {leak.feature for leak in leaks} == {"tomorrow", "whole_average", "last_ten_changed"}
    assert all(leak.at in KNOWN for leak in leaks)
    assert all(leak.reason for leak in leaks)


async def test_a_row_that_appears_later_is_a_leak() -> None:
    async def late(as_of: datetime) -> FeatureTable:
        full = await build(as_of)
        if as_of == KNOWN[-1]:
            return full
        return full.until(as_of - timedelta(days=1))

    leaks = await find_leaks(late, await late(KNOWN[-1]))
    assert any("row" in leak.reason for leak in leaks)


def test_a_column_that_already_contains_the_answer_is_suspicious() -> None:
    """Cutting cannot find this one, because the value was wrong before it arrived."""
    returns = np.append(np.diff(np.log(PRICES)), np.nan)
    noise = np.random.default_rng(2).normal(0, 1, (200, 3))
    values = np.column_stack([returns, returns + noise[:, 0] * 0.005, noise[:, 1], noise[:, 2]])
    table = FeatureTable(ID, KNOWN[-1], KNOWN, ("answer", "nearly", "noise", "other"), values, "")
    assert {leak.feature for leak in too_good(table, PRICES)} == {"answer", "nearly"}


def test_too_few_rows_prove_nothing() -> None:
    short = FeatureTable(ID, KNOWN[-1], KNOWN[:20], ("a",), PRICES[:20, None], "")
    assert too_good(short, PRICES[:20]) == []
