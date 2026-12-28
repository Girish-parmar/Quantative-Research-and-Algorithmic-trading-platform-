from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import pytest

from quantdesk.core.domain import InvalidRecordError, Session, Timeframe

OPENS = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
FULL = Session(date(2024, 1, 2), OPENS, OPENS + timedelta(hours=6.5))


@pytest.mark.parametrize(
    ("timeframe", "count"), [("1m", 390), ("5m", 78), ("15m", 26), ("30m", 13), ("1h", 7), ("1d", 1)]
)
def test_bars_fill_the_session_exactly(timeframe: str, count: int) -> None:
    bars = FULL.bar_times(Timeframe(timeframe))
    assert len(bars) == count
    assert bars[0][0] == FULL.opens
    assert bars[-1][1] == FULL.closes
    assert all(before[1] == after[0] for before, after in pairwise(bars))


def test_the_bar_of_a_moment_includes_its_start_and_not_its_end() -> None:
    five = timedelta(minutes=5)
    assert FULL.bar_at(OPENS, Timeframe.M5) == (OPENS, OPENS + five)
    assert FULL.bar_at(OPENS + five, Timeframe.M5) == (OPENS + five, OPENS + 2 * five)
    assert FULL.bar_at(FULL.closes - timedelta(minutes=1), Timeframe.H1) == (
        OPENS + timedelta(hours=6),
        FULL.closes,
    )
    assert FULL.bar_at(OPENS - timedelta(seconds=1), Timeframe.M5) is None
    assert FULL.bar_at(FULL.closes, Timeframe.M5) is None


def test_an_impossible_session_is_refused() -> None:
    with pytest.raises(InvalidRecordError):
        Session(date(2024, 1, 2), FULL.closes, FULL.opens)
    with pytest.raises(InvalidRecordError):
        Session(date(2024, 1, 2), OPENS.replace(tzinfo=None), FULL.closes)
