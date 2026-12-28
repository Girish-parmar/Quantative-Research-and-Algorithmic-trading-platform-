from datetime import UTC, datetime
from decimal import Decimal as D

import pytest
from history_samples import CALENDAR, END, START, clean

from quantdesk.core.domain import Timeframe
from quantdesk.history.errors import BadFileError
from quantdesk.history.providers.csv_file import read_csv
from quantdesk.history.providers.synthetic import synthetic_bars

DAILY = """date,open,high,low,close,volume
2024-01-02,470.10,473.5,469,472.65,1000
2024-01-03,472,472,467.25,468.79,2000
"""


def test_made_up_data_is_the_same_on_every_run() -> None:
    assert clean(seed=1) == clean(seed=1)
    assert clean(seed=1) != clean(seed=2)


def test_made_up_data_has_known_answers() -> None:
    sessions = CALENDAR.sessions(START, END)
    flat = synthetic_bars(
        sessions, Timeframe.D1, seed=1, first_price=D(100), daily_change=D("0.01"), noise=D(0)
    )
    assert [bar.close for bar in flat[:3]] == [D("101.00"), D("102.01"), D("103.03")]
    assert len(clean(Timeframe.M1)) == len(sessions) * 390
    assert len(clean(Timeframe.H1)) == len(sessions) * 7  # the last hour has 30 minutes


def test_a_daily_file_gets_the_times_of_the_trading_day() -> None:
    bars = read_csv(DAILY, Timeframe.D1, "America/New_York", CALENDAR)
    assert bars[0].start == datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
    assert bars[0].end == datetime(2024, 1, 2, 21, 0, tzinfo=UTC)
    assert bars[0].close == D("472.65")


def test_the_time_zone_of_a_minute_file_is_used() -> None:
    text = "time,open,high,low,close,volume\n2024-07-01 09:30,1,2,1,2,5\n"
    bars = read_csv(text, Timeframe.M5, "America/New_York", CALENDAR)
    assert bars[0].start == datetime(2024, 7, 1, 13, 30, tzinfo=UTC)
    assert bars[0].end == datetime(2024, 7, 1, 13, 35, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "date,open,high,low,close\n2024-01-02,1,1,1,1\n",
        DAILY.replace("470.10", "abc"),
        DAILY.replace("470.10", ""),
        DAILY.replace("470.10", '"470,10"'),
        DAILY.replace("2024-01-02", "01/02/2024"),
        DAILY.replace("2024-01-02", "2024-01-06"),
        DAILY + "2024-01-04,1,1\n",
        "date,open,high,low,close,volume\n",
        DAILY + "x" * 200_000,
    ],
)  # fmt: skip
def test_an_unclear_file_is_refused_with_the_line(text: str) -> None:
    """6 January 2024 is a Saturday."""
    with pytest.raises(BadFileError):
        read_csv(text, Timeframe.D1, "America/New_York", CALENDAR)


@pytest.mark.parametrize("name", ["", "Mars/Base", "../../etc/passwd", "x" * 5000, "a\0b"])
def test_a_time_zone_that_does_not_exist_is_refused(name: str) -> None:
    with pytest.raises(BadFileError, match="time zone"):
        read_csv(DAILY, Timeframe.D1, name, CALENDAR)
