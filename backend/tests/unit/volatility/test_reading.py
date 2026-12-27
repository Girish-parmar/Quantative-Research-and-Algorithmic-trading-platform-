"""The table of the analytics specification, section 4."""

import pytest

from quantdesk.volatility.models import Choices, Reading, read_risk

CHOICES = Choices()


@pytest.mark.parametrize(
    ("percentile", "change", "earnings", "expected", "signal"),
    [
        (0.8, -1.5, False, Reading.EXPENSIVE_COOLING, -1),
        (0.8, 1.5, False, Reading.EXPENSIVE_RISING, 0),
        (0.2, 1.5, False, Reading.CHEAP_WAKING, 1),
        (0.2, -1.5, False, Reading.QUIET, 0),
        (0.5, -1.5, False, Reading.NONE, 0),
        (0.8, 0.5, False, Reading.NONE, 0),
        (0.7, -1.5, False, Reading.NONE, 0),  # "above" its 70th percentile
        (0.3, 1.5, False, Reading.NONE, 0),
        (0.8, -1.0, False, Reading.NONE, 0),
        (0.8, -1.5, True, Reading.EVENT_PASSED, None),
        (0.2, 1.5, True, Reading.CHEAP_WAKING, 1),  # a rise is not the fall after an event
        (0.8, -1.5, None, Reading.EVENT_UNKNOWN, None),
    ],
)
def test_the_table(
    percentile: float, change: float, earnings: bool | None, expected: Reading, signal: float | None
) -> None:
    assert read_risk(percentile, change, earnings, CHOICES) == (expected, signal)


def test_the_limits_can_be_changed() -> None:
    assert read_risk(0.65, -1.5, False, Choices(high=0.6))[0] is Reading.EXPENSIVE_COOLING
