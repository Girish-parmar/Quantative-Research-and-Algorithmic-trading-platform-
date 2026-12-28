"""Sections 1 and 2 of the analytics specification."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest

from quantdesk.options_analytics.buildup import BuildUpInput, classify, true_build_up
from quantdesk.options_analytics.models import BuildUp, Choices, Position

NEAR, FAR = date(2026, 3, 20), date(2026, 4, 17)
C = Choices()


def position(before: int | None, now: int | None, delta: float | None = 0.5, **changes: Any) -> Position:
    values: dict[str, Any] = {
        "expiry": NEAR,
        "strike": D(100),
        "multiplier": D(100),
        "before": before,
        "now": now,
    }
    values |= {"delta_before": delta, "volume": 500}
    return Position(**(values | changes))


def day(positions: list[Position], **changes: Any) -> BuildUpInput:
    values: dict[str, Any] = {
        "positions": tuple(positions), "price_change": 0.02, "daily_volatility": 0.01,
        "past_volumes": tuple([400.0] * 20), "expected_expiries": frozenset(p.expiry for p in positions),
        "problems": (),
    }  # fmt: skip
    return BuildUpInput(**(values | changes))


@pytest.mark.parametrize(
    ("price", "interest", "reading", "signal"),
    [
        (0.02, 0.05, BuildUp.LONG_BUILD_UP, 1),
        (-0.02, 0.05, BuildUp.SHORT_BUILD_UP, -1),
        (0.02, -0.05, BuildUp.SHORT_COVERING, 0.5),
        (-0.02, -0.05, BuildUp.LONG_UNWINDING, -0.5),
        (0.0029, 0.05, BuildUp.NONE, 0),  # the price moved less than 0.3 of a normal day
        (0.003, 0.03, BuildUp.LONG_BUILD_UP, 1),  # exactly at both limits
        (0.02, 0.029, BuildUp.NONE, 0),
        (0, 0.05, BuildUp.NONE, 0),
        (0.02, 0, BuildUp.NONE, 0),
    ],
)
def test_the_table(price: float, interest: float, reading: BuildUp, signal: float) -> None:
    assert classify(price, interest, 0.01, C) == (reading, signal)


def test_all_four_checks_give_the_full_signal() -> None:
    found = true_build_up(day([position(1000, 1100), position(1000, 1100, expiry=FAR)]), C)
    assert (found.reading, found.signal, found.score) == (BuildUp.LONG_BUILD_UP, 1, 1)
    assert found.interest_change == pytest.approx(0.1)
    assert found.checks == {"all_expiries": True, "volume": True, "risk_weighted": True, "clean_day": True}


def test_three_checks_give_three_quarters_of_the_signal() -> None:
    quiet = true_build_up(day([position(1000, 1100)], past_volumes=tuple([501.0] * 20)), C)
    assert (quiet.score, quiet.signal) == (0.75, 0.75)
    assert quiet.checks["volume"] is False


def test_a_pure_roll_is_no_build_up() -> None:
    found = true_build_up(day([position(1000, 0), position(200, 1200, expiry=FAR)]), C)
    assert (found.reading, found.signal) == (BuildUp.NONE, 0)


def test_new_positions_far_from_the_price_do_not_pass_the_risk_check() -> None:
    """Many cheap options: 20% more contracts, but only 1% more risk."""
    found = true_build_up(day([position(1000, 1000, 0.6), position(1000, 1400, 0.015, strike=D(150))]), C)
    assert found.interest_change == pytest.approx(0.2)
    assert found.risk_change == pytest.approx(6 / 615)
    assert found.checks["risk_weighted"] is False
    assert found.signal == 0.75


def test_a_delta_change_without_new_positions_gives_zero() -> None:
    """Only yesterday's delta is known here, so today's cannot matter."""
    found = true_build_up(day([position(1000, 1000, 0.2), position(1000, 1000, 0.9)]), C)
    assert (found.interest_change, found.risk_change) == (0, 0)
    assert (found.reading, found.signal) == (BuildUp.NONE, 0)


@pytest.mark.parametrize("problem", ["there was a split", "a contract was adjusted"])
def test_an_unclean_day_gives_no_signal(problem: str) -> None:
    found = true_build_up(day([position(1000, 1100)], problems=(problem,)), C)
    assert (found.signal, found.checks["clean_day"]) == (None, False)
    assert problem in found.reason


def test_a_missing_expiry_gives_no_signal() -> None:
    found = true_build_up(day([position(1000, 1100)], expected_expiries=frozenset({NEAR, FAR})), C)
    assert found.signal is None
    assert found.checks["all_expiries"] is False
    assert found.checks["clean_day"] is False
    assert "2026-04-17" in found.reason
    half = true_build_up(day([position(1000, 1100), position(900, None, expiry=FAR)]), C)
    assert half.signal is None


def test_bad_quotes_on_much_of_the_open_interest_give_no_signal() -> None:
    few = true_build_up(day([position(1000, 1100), position(100, 110, None)]), C)
    assert few.signal == 1  # 9% without a delta
    many = true_build_up(day([position(1000, 1100), position(200, 220, None)]), C)
    assert many.signal is None
    assert "quote" in many.reason


def test_unknown_volume_or_too_few_past_days_fail_the_volume_check() -> None:
    assert true_build_up(day([position(1000, 1100, volume=None)]), C).checks["volume"] is False
    assert true_build_up(day([position(1000, 1100)], past_volumes=(1.0,) * 19), C).checks["volume"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"price_change": None},
        {"daily_volatility": None},
        {"positions": ()},
        {"positions": (position(0, 50),)},
    ],
)
def test_missing_numbers_give_no_signal(change: dict[str, Any]) -> None:
    found = true_build_up(replace(day([position(1000, 1100)]), **change), C)
    assert found.signal is None
    assert found.reason
