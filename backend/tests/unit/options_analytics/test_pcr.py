"""Section 3 of the analytics specification."""

from datetime import date, timedelta
from decimal import Decimal as D
from math import sqrt
from typing import Any

import pytest

from quantdesk.instruments.models import Right
from quantdesk.options_analytics.models import Choices, Holding
from quantdesk.options_analytics.pcr import expected_move, put_call_ratios

TODAY = date(2026, 3, 2)
C = Choices()


def holding(right: Right, interest: int | None = 1000, **changes: Any) -> Holding:
    values: dict[str, Any] = {
        "expiry": TODAY + timedelta(days=30), "strike": D(100), "right": right, "multiplier": D(100),
        "open_interest": interest, "volume": 100, "delta": 0.5 if right is Right.CALL else -0.5,
    }  # fmt: skip
    return Holding(**(values | changes))


CALL, PUT = Right.CALL, Right.PUT


def test_the_two_plain_ratios() -> None:
    found = put_call_ratios([holding(CALL, 2000), holding(PUT, 3000, volume=40)], TODAY, 100, 0.2, C)
    assert (found.interest.value, found.volume.value) == (1.5, 0.4)


def test_expected_move() -> None:
    assert expected_move(100, 0.2, 30) == pytest.approx(100 * 0.2 * sqrt(30 / 365))


def test_the_modified_ratio_by_hand() -> None:
    """One expected move is 5.73, so the strike 107 is left out, and so are 6 and 61 days."""
    near, far = TODAY + timedelta(days=6), TODAY + timedelta(days=61)
    positions = [
        holding(CALL, 2000, delta=0.6),
        holding(CALL, 9000, strike=D(107)),
        holding(CALL, 9000, expiry=near),
        holding(PUT, 1000, delta=-0.4, strike=D(95)),
        holding(PUT, 500, delta=-0.5, multiplier=D(10)),
        holding(PUT, 9000, expiry=far),
    ]
    found = put_call_ratios(positions, TODAY, 100, 0.2, C)
    assert found.modified.value == pytest.approx((0.4 * 1000 * 100 + 0.5 * 500 * 10) / (0.6 * 2000 * 100))
    assert found.interest.value == pytest.approx(10500 / 20000)


@pytest.mark.parametrize("days", [7, 60])
def test_the_first_and_last_day_count(days: int) -> None:
    expiry = TODAY + timedelta(days=days)
    pair = [holding(CALL, expiry=expiry), holding(PUT, expiry=expiry)]
    assert put_call_ratios(pair, TODAY, 100, 0.2, C).modified.value == pytest.approx(1)


def test_too_few_calls_give_no_value() -> None:
    found = put_call_ratios([holding(CALL, 999), holding(PUT, 5000)], TODAY, 100, 0.2, C)
    for ratio in (found.interest, found.volume, found.modified):
        assert ratio.value is None
        assert ratio.reason


def test_missing_is_not_zero() -> None:
    no_puts = put_call_ratios([holding(CALL)], TODAY, 100, 0.2, C)
    assert no_puts.interest.value is None
    unknown = put_call_ratios([holding(CALL), holding(PUT, None)], TODAY, 100, 0.2, C)
    assert unknown.interest.value is None
    real_zero = put_call_ratios([holding(CALL), holding(PUT, 0)], TODAY, 100, 0.2, C)
    assert real_zero.interest.value == 0
    quiet = put_call_ratios([holding(CALL, volume=0), holding(PUT)], TODAY, 100, 0.2, C)
    assert quiet.volume.value is None
    for spot, volatility in ((None, 0.2), (100, None)):
        assert (
            put_call_ratios([holding(CALL), holding(PUT)], TODAY, spot, volatility, C).modified.value is None
        )
    no_delta = put_call_ratios([holding(CALL), holding(PUT, delta=None)], TODAY, 100, 0.2, C)
    assert no_delta.modified.value is None
    assert no_delta.interest.value == 1
