"""Section 10 of the analytics specification."""

from collections.abc import Mapping
from decimal import Decimal as D
from typing import Any

import pytest

from quantdesk.options_analytics.models import Choices, Trigger
from quantdesk.options_analytics.unwinding import UnwindingInput, watch

C = Choices()
CALLS = {D(95): 9000, D(100): 100, D(105): 5000, D(110): 2000}
PUTS = {D(90): 1000, D(95): 6000, D(100): 200, D(105): 9000}


def change(side: Mapping[D, int], strike: int, now: int) -> dict[D, int]:
    return {**side, D(strike): now}


def day(**changes: Any) -> UnwindingInput:
    values: dict[str, Any] = {
        "price_before": 101.0, "price_now": 103.5, "implied_volatility": 0.4, "days_left": 10,
        "calls_before": CALLS, "calls_now": CALLS, "puts_before": PUTS, "puts_now": PUTS,
        "next_calls_change": 0, "next_puts_change": 0,
    }  # fmt: skip
    return UnwindingInput(**(values | changes))


def test_the_strikes_are_fixed_with_yesterdays_data() -> None:
    """Today the strike 110 has the most, but yesterday it was 105."""
    found = watch(day(calls_now=change(CALLS, 105, 1000)), C)
    assert (found.call_strike, found.put_strike) == (D(105), D(95))


def test_the_call_side_unwinds_while_the_price_rises() -> None:
    found = watch(day(calls_now=change(CALLS, 105, 4500)), C)  # exactly 10% less
    assert (found.trigger, found.signal) == (Trigger.CEILING_WEAKENING, 1)
    assert found.call_change == pytest.approx(-0.1)


def test_the_put_side_unwinds_while_the_price_falls() -> None:
    found = watch(day(price_now=96, puts_now=change(PUTS, 95, 5000)), C)
    assert (found.trigger, found.signal) == (Trigger.FLOOR_WEAKENING, -1)


@pytest.mark.parametrize(
    "changes",
    [
        {"calls_now": change(CALLS, 105, 4501)},  # less than 10%
        {"calls_now": change(CALLS, 105, 4000), "price_now": 101.5},
        {"calls_now": change(CALLS, 105, 4000), "price_before": 104.5},  # it fell
        {"puts_now": change(PUTS, 95, 100)},  # the put side, but the price rises
        {},
    ],
)
def test_no_trigger(changes: dict[str, Any]) -> None:
    found = watch(day(**changes), C)
    assert (found.trigger, found.signal) == (Trigger.NONE, 0)


def test_both_sides_unwind() -> None:
    both = day(
        price_before=99, price_now=100, implied_volatility=1.0,
        calls_before={D(105): 5000}, calls_now={D(105): 4000},
        puts_before={D(95): 5000}, puts_now={D(95): 4000},
    )  # fmt: skip
    found = watch(both, C)
    assert (found.trigger, found.signal) == (Trigger.BOTH_SIDES, 0)


def test_the_same_amount_in_the_next_expiry_is_a_roll() -> None:
    gone = {"calls_now": change(CALLS, 105, 4000)}
    rolled = watch(day(**gone, next_calls_change=1000), C)
    assert (rolled.trigger, rolled.signal) == (Trigger.ROLL, 0)
    assert watch(day(**gone, next_calls_change=300), C).trigger is Trigger.CEILING_WEAKENING
    unknown = watch(day(**gone, next_calls_change=None), C)
    assert unknown.signal is None
    assert "next expiry" in unknown.reason


@pytest.mark.parametrize("left", [0, 1, 2])
def test_the_last_two_days_are_ignored(left: int) -> None:
    found = watch(day(calls_now=change(CALLS, 105, 100), days_left=left), C)
    assert found.signal is None
    assert "expiry" in found.reason


@pytest.mark.parametrize(
    "changes",
    [
        {"implied_volatility": None},
        {"price_now": None},
        {"price_before": None},
        {"calls_now": {D(110): 5}},  # nothing is known about the fixed strike today
        {"calls_before": {}},
        {"puts_before": {D(105): 100}},  # no put strike below the price
    ],
)
def test_missing_numbers_give_no_signal(changes: dict[str, Any]) -> None:
    found = watch(day(**changes), C)
    assert found.signal is None
    assert found.reason
