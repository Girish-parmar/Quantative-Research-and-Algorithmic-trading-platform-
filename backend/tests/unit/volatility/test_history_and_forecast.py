import json
from itertools import pairwise
from math import log, sqrt
from pathlib import Path
from statistics import fmean, variance
from typing import Any

import numpy as np
import pytest
from indicator_samples import reference_bars

from quantdesk.indicators.models import Bars
from quantdesk.volatility.forecast import (
    compare,
    garch,
    garch_weights,
    har,
    last_month,
)
from quantdesk.volatility.historical import close_to_close, daily_variances, parkinson, yang_zhang
from quantdesk.volatility.percentile import place

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parents[2] / "fixtures/volatility_reference.json").read_text(encoding="utf-8")
)


def rows(bars: Bars) -> list[tuple[float, float, float, float]]:
    return list(zip(*(getattr(bars, n).tolist() for n in ("open", "high", "low", "close")), strict=True))


def test_yang_zhang_equals_the_formula_written_out() -> None:
    bars, n = reference_bars().first(60), 20
    last = rows(bars)[-n - 1 :]
    pairs = list(pairwise(last))
    overnight = [log(now[0] / before[3]) for before, now in pairs]
    day = [log(now[3] / now[0]) for _, now in pairs]
    inside = [log(h / c) * log(h / o) + log(l / c) * log(l / o) for _, (o, h, l, c) in pairs]  # noqa: E741
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    expected = variance(overnight) + k * variance(day) + (1 - k) * fmean(inside)
    found = yang_zhang(bars, n)
    assert found[-1] == pytest.approx(sqrt(252 * expected))
    assert np.isnan(found[:n]).all()
    assert not np.isnan(found[n:]).any()


def test_close_and_parkinson_equal_the_formula_written_out() -> None:
    bars, n = reference_bars().first(60), 20
    last = rows(bars)[-n - 1 :]
    returns = [log(b[3] / a[3]) for a, b in pairwise(last)]
    assert close_to_close(bars, n)[-1] == pytest.approx(sqrt(252 * variance(returns)))
    ranges = [log(h / l) ** 2 for _, h, l, _ in last[1:]]  # noqa: E741
    assert parkinson(bars, n)[-1] == pytest.approx(sqrt(252 * fmean(ranges) / (4 * log(2))))


def test_bad_prices_give_no_value_only_where_they_are_used() -> None:
    bars = reference_bars()
    bars.close[100] = 0
    for estimate in (close_to_close, parkinson, yang_zhang):
        found = estimate(bars, 20)
        assert np.isfinite(found[200])
    assert np.isnan(yang_zhang(bars, 20)[100:121]).all()
    assert np.isnan(close_to_close(bars.first(5), 20)).all()


def test_the_estimates_find_a_known_volatility() -> None:
    """Prices made with 20% a year, in small steps so that high and low are real."""
    random = np.random.default_rng(3)
    steps = random.normal(0, 0.2 / sqrt(252 * 400), (2000, 400))
    path = np.exp(np.cumsum(steps).reshape(2000, 400))
    bars = Bars(np.arange(2000) * 86400, path[:, 0], path.max(1), path.min(1), path[:, -1], np.ones(2000))
    for estimate in (close_to_close, parkinson, yang_zhang):
        assert np.nanmean(estimate(bars, 20)) == pytest.approx(0.2, rel=0.06)


def test_har_matches_the_reference() -> None:
    sample = REFERENCE["har"]
    expected = float(np.clip(sample["forecast"], *sample["range"]))
    assert har(np.array(sample["variances"]), 21) == pytest.approx(expected, rel=1e-8)


def test_garch_matches_the_reference() -> None:
    sample = REFERENCE["garch"]
    returns = np.array(sample["returns"])
    alpha, beta = garch_weights(returns)
    assert alpha == pytest.approx(sample["alpha"], abs=0.02)
    assert beta == pytest.approx(sample["beta"], abs=0.03)
    assert garch(returns, 21) == pytest.approx(sample["variance"], rel=0.1)


def test_forecasts_use_only_the_past() -> None:
    bars = reference_bars()
    variances = daily_variances(bars)
    returns = np.diff(np.log(bars.close), prepend=np.nan)
    for name, series in ((har, variances), (last_month, variances), (garch, returns)):
        early = name(series[:259], 21)
        changed = series.copy()
        changed[259:] = 9
        assert name(changed[:259], 21) == early


def test_too_little_or_bad_data_gives_no_forecast() -> None:
    short, flat = np.full(200, 1e-4), np.zeros(600)
    holes = np.where(np.arange(600) % 2 == 0, np.nan, 1e-4)
    for model in (har, garch):
        assert model(short, 21) is None
        assert model(flat, 21) is None
        assert model(holes, 21) is None
    assert last_month(np.full(10, 1e-4), 21) is None
    assert last_month(np.full(30, 1e-4), 21) == pytest.approx(1e-4)


def test_the_models_are_compared_on_days_they_have_not_seen() -> None:
    random = np.random.default_rng(8)
    level = np.exp(np.cumsum(random.normal(0, 0.05, 900)) * 0.5 - 9)
    returns = random.normal(0, 1, 900) * np.sqrt(level)
    found = compare(level, returns, 21)
    assert found.periods == 12
    assert set(found.errors) == {"har", "garch", "last_month"}
    assert all(error > 0 for error in found.errors.values())
    assert compare(level[:300], returns[:300], 21).periods < 12


def test_place_by_hand() -> None:
    history = [float(n) for n in range(1, 201)]
    found = place(history, 50.5)
    assert found is not None
    assert (found.percentile, found.lowest, found.median, found.highest, found.count) == (
        0.25,
        1,
        100.5,
        200,
        200,
    )
    assert found.rank == pytest.approx(49.5 / 199)
    outside = place(history, 300)
    assert outside is not None
    assert outside.percentile == 1
    assert outside.rank == pytest.approx(299 / 199)


def test_place_counts_equal_values_as_not_below() -> None:
    found = place([1.0] * 100 + [2.0] * 100, 2.0)
    assert found is not None
    assert found.percentile == 0.5


def test_place_uses_the_last_252_known_values_and_needs_126() -> None:
    history = [1000.0] * 50 + [float(n) for n in range(252)]
    found = place(history, 126)
    assert found is not None
    assert (found.count, found.highest, found.percentile) == (252, 251, 0.5)
    assert place([float(n) for n in range(125)], 5) is None
    assert place([float("nan")] * 200 + [1.0] * 5, 5) is None
    assert place([3.0] * 200, 3.0) is None  # highest equals lowest
    assert place([float(n) for n in range(200)], float("nan")) is None
