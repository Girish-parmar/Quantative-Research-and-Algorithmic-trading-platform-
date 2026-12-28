"""Section 8 of the analytics specification."""

import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.options_analytics.seasonality import (
    Kind,
    Pattern,
    describe,
    different,
    discoveries,
    find_patterns,
    places,
    student_t,
)

REFERENCE = json.loads((Path(__file__).parents[2] / "fixtures/seasonality_reference.json").read_text())


def trading_days(first: date, last: date) -> list[date]:
    found, year = [], UsCalendar()
    day = first
    while day <= last:
        if year.session(day):
            found.append(day)
        day = date.fromordinal(day.toordinal() + 1)
    return found


DAYS = trading_days(date(2010, 1, 4), date(2025, 12, 31))
AHEAD = trading_days(date(2026, 1, 1), date(2026, 2, 28))


def closes(extra: dict[date, float] | None = None, seed: int = 1, noise: float = 0.01) -> dict[date, float]:
    steps = np.random.default_rng(seed).normal(0.0003, noise, len(DAYS))
    steps += [(extra or {}).get(day, 0) for day in DAYS]
    return dict(zip(DAYS, (100 * np.exp(np.cumsum(steps))).tolist(), strict=True))


def named(patterns: list[Pattern], kind: Kind, label: str) -> Pattern:
    return next(p for p in patterns if (p.kind, p.label) == (kind, label))


# ---- the statistics, against scipy and statsmodels ----


def test_the_t_distribution_matches_scipy() -> None:
    for freedom, t, two_sided, limit in REFERENCE["t"]:
        assert student_t(t, freedom) == pytest.approx(two_sided, rel=1e-9)
        assert student_t(limit, freedom) == pytest.approx(0.05, rel=1e-9)


def test_the_comparison_and_the_range_match_scipy() -> None:
    for case in REFERENCE["welch"]:
        a, b = np.array(case["a"]), np.array(case["b"])
        assert different(a, b) == pytest.approx(case["p"], rel=1e-8)
        found = describe(a)
        assert (found.low, found.high) == pytest.approx((case["low"], case["high"]), rel=1e-6)


def test_the_correction_matches_statsmodels() -> None:
    for case in REFERENCE["bh"]:
        assert discoveries(case["p"], 0.10) == case["keep"]
    assert discoveries([], 0.10) == []


def test_the_correction_by_hand() -> None:
    """Limits are 0.025, 0.05, 0.075 and 0.1. The third passes, so the second does too."""
    assert discoveries([0.9, 0.06, 0.074, 0.01], 0.10) == [False, True, True, True]


def test_describe_shows_the_numbers_of_the_specification() -> None:
    found = describe(np.array([0.01, 0.02, -0.03, 0.0]))
    assert (found.average, found.win_rate, found.count) == (0, 0.5, 4)
    assert found.median == pytest.approx(0.005)
    assert found.low is not None
    assert found.low < 0 < (found.high or 0)
    one = describe(np.array([0.01]))
    assert (one.count, one.low, one.high) == (1, None, None)
    none = describe(np.array([]))
    assert none.average is None
    assert none.median is None
    assert (none.win_rate, none.count) == (None, 0)


# ---- which day is what ----


def test_the_place_of_a_day() -> None:
    days = trading_days(date(2026, 1, 1), date(2026, 4, 30))
    friday = places(date(2026, 1, 30), days)
    assert friday == {Kind.MONTH: "January", Kind.WEEKDAY: "Friday", Kind.MONTH_END: "-1"}
    assert places(date(2026, 2, 2), days)[Kind.MONTH_END] == "+1"
    assert Kind.MONTH_END not in places(date(2026, 2, 10), days)
    # The third Friday of January 2026 is the 16th.
    for day in range(12, 17):
        assert places(date(2026, 1, day), days)[Kind.EXPIRY_WEEK] == "Expiry week"
    # Good Friday 2026 is April 3. A closed third Friday still belongs to its week.
    assert Kind.EXPIRY_WEEK not in places(date(2026, 4, 2), days)
    assert places(date(2026, 4, 14), days)[Kind.EXPIRY_WEEK] == "Expiry week"


# ---- the patterns ----


def test_every_pattern_shows_its_sample_size() -> None:
    patterns = find_patterns(DAYS, closes(), DAYS + AHEAD, frozenset())
    assert len(patterns) == 12 + 5 + 6 + 1
    for pattern in patterns:
        assert pattern.whole.count > 0
        assert pattern.first_half.count + pattern.second_half.count == pattern.whole.count
        assert pattern.tested_together == 24
    assert named(patterns, Kind.MONTH, "January").whole.count == 15  # the first one has no close before it
    assert named(patterns, Kind.MONTH, "March").whole.count == 16
    assert named(patterns, Kind.EXPIRY_WEEK, "Expiry week").whole.count == 16 * 12


def test_a_real_pattern_is_found() -> None:
    mondays = {day: 0.004 for day in DAYS if day.weekday() == 0}
    found = named(find_patterns(DAYS, closes(mondays), DAYS + AHEAD, frozenset()), Kind.WEEKDAY, "Monday")
    assert (found.passed, found.signal) == (True, 1)
    falls = {day: -0.004 for day in DAYS if day.weekday() == 0}
    found = named(find_patterns(DAYS, closes(falls), DAYS + AHEAD, frozenset()), Kind.WEEKDAY, "Monday")
    assert (found.passed, found.signal) == (True, -1)


def test_chance_alone_rarely_gives_a_pattern() -> None:
    """Without a correction, 24 tests at 10% would find about two in each made-up history."""
    corrected = plain = 0
    for seed in range(30):
        patterns = find_patterns(DAYS, closes(seed=seed), DAYS + AHEAD, frozenset())
        corrected += any(p.passed for p in patterns)
        plain += sum((p.chance or 1) <= 0.10 for p in patterns)
    assert plain > 40
    assert corrected <= 7


def test_a_pattern_only_in_one_half_gives_no_signal() -> None:
    """Strong and good in the first years, weak and bad later."""
    middle = DAYS[len(DAYS) // 2]
    change = {day: 0.012 if day < middle else -0.003 for day in DAYS if day.weekday() == 0}
    found = named(find_patterns(DAYS, closes(change), DAYS + AHEAD, frozenset()), Kind.WEEKDAY, "Monday")
    assert found.passed is True
    assert found.signal == 0
    assert "halves" in found.reason


def test_too_few_years_or_days_are_not_tested() -> None:
    recent = [day for day in DAYS if day.year >= 2024]
    prices = {day: price for day, price in closes().items() if day in set(recent)}
    patterns = find_patterns(recent, prices, recent + AHEAD, frozenset())
    march = named(patterns, Kind.MONTH, "March")
    assert (march.whole.count, march.chance, march.signal) == (2, None, None)
    assert "10" in march.reason
    week = named(patterns, Kind.EXPIRY_WEEK, "Expiry week")
    assert (week.whole.count, week.signal) == (24, None)
    # 5 weekdays could have 100 observations in two years, but holidays leave some with fewer.
    tested = [p for p in patterns if p.chance is not None]
    assert {p.tested_together for p in patterns} == {len(tested)}
    assert {p.kind for p in tested} == {Kind.WEEKDAY}


def test_a_split_and_a_missing_price_are_not_returns() -> None:
    split, gone = date(2020, 8, 31), date(2015, 6, 10)
    prices = closes()
    halved = {day: price / 4 if day >= split else price for day, price in prices.items() if day != gone}
    clean = named(find_patterns(DAYS, prices, DAYS + AHEAD, frozenset()), Kind.WEEKDAY, "Monday")
    found = named(find_patterns(DAYS, halved, DAYS + AHEAD, frozenset({split})), Kind.WEEKDAY, "Monday")
    assert found.whole.count == clean.whole.count - 1  # August 31, 2020 was a Monday
    assert found.whole.low is not None
    assert found.whole.low > -0.01
    august = named(find_patterns(DAYS, halved, DAYS + AHEAD, frozenset({split})), Kind.MONTH, "August")
    assert august.whole.count == 15
    thursday = named(find_patterns(DAYS, halved, DAYS + AHEAD, frozenset({split})), Kind.WEEKDAY, "Thursday")
    plain = named(find_patterns(DAYS, prices, DAYS + AHEAD, frozenset()), Kind.WEEKDAY, "Thursday")
    assert thursday.whole.count == plain.whole.count - 1  # the day after the missing one


def test_an_unfinished_month_or_week_does_not_count() -> None:
    cut = [day for day in DAYS if day <= date(2025, 12, 17)]
    prices = {day: price for day, price in closes().items() if day <= cut[-1]}
    patterns = find_patterns(cut, prices, DAYS + AHEAD, frozenset())
    assert named(patterns, Kind.MONTH, "December").whole.count == 15
    assert named(patterns, Kind.EXPIRY_WEEK, "Expiry week").whole.count == 16 * 12 - 1


def test_flat_prices_give_no_pattern() -> None:
    patterns = find_patterns(DAYS, dict.fromkeys(DAYS, 5.0), DAYS + AHEAD, frozenset())
    assert not any(p.passed for p in patterns)
    assert {p.signal for p in patterns} == {0}
