from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.options_analytics.signals import (
    CommonSignal,
    Direction,
    combine,
    overlap,
    ratio_signal,
    to_signal,
)
from quantdesk.volatility.models import Measure, Quality

NOW, SHARE = datetime(2026, 3, 3, 15, tzinfo=UTC), uuid4()


def measure(name: str, signal: float | None, reason: str = "") -> Measure:
    known = NOW.replace(hour=12)
    return Measure(name, 1.0, signal, NOW, known, "sample", 1, Quality.GOOD, date(2026, 3, 2), reason)


def test_a_measure_becomes_a_common_signal() -> None:
    found = to_signal(SHARE, measure("build_up", 0.75))
    assert (found.name, found.value, found.data_day) == ("build_up", 0.75, date(2026, 3, 2))
    assert found.known_at == NOW.replace(hour=12)


def test_a_measure_without_a_signal_cannot_become_one() -> None:
    with pytest.raises(AnalyticsError, match="no clean day"):
        to_signal(SHARE, measure("build_up", None, "no clean day"))


def test_every_signal_is_for_research_only() -> None:
    """There is no way here to mark one as ready for a strategy."""
    found = to_signal(SHARE, measure("build_up", 1))
    assert found.research_only is True
    assert "research_only" not in {field.name for field in fields(CommonSignal)}
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        found.research_only = False  # type: ignore[misc]
    with pytest.raises(TypeError):
        replace(found, research_only=False)  # type: ignore[call-arg]


def test_follow_and_fade_are_opposite_and_chosen_by_the_person() -> None:
    """More puts than usual: "follow" expects a fall, "fade" a rise."""
    assert ratio_signal(0.9, Direction.FOLLOW) == pytest.approx(-0.8)
    assert ratio_signal(0.9, Direction.FADE) == pytest.approx(0.8)
    assert ratio_signal(0.5, Direction.FADE) == 0


def test_equal_weights_and_missing_ones_are_left_out() -> None:
    found = combine([measure("a", 1), measure("b", -0.5), measure("c", None, "old data")])
    assert found.signal == pytest.approx(0.25)
    assert found.sample_size == 2
    assert "c: old data" in found.reason
    nothing = combine([measure("a", None, "x")])
    assert (nothing.signal, nothing.value) == (None, None)
    assert combine([measure("a", 1), measure("b", -1)]).signal == 0


def test_overlap_shows_how_closely_measures_move_together() -> None:
    days = [date(2026, 1, 1 + n) for n in range(31)]
    up = {day: float(index % 5) for index, day in enumerate(days)}
    histories = {
        "a": up,
        "b": {day: 2 * value + 1 for day, value in up.items()},
        "c": {day: -value for day, value in up.items()},
        "flat": dict.fromkeys(days, 1.0),
        "short": {days[0]: 1.0},
    }
    found = overlap(histories)
    assert found[("a", "b")] == pytest.approx(1)
    assert found[("a", "c")] == pytest.approx(-1)
    assert found[("a", "flat")] is None
    assert found[("a", "short")] is None
