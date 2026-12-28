from datetime import UTC, date, datetime, timedelta

import pytest
from calendar_samples import CLOSED, EARLY, PUBLISHED

from quantdesk.market_events.errors import CalendarError
from quantdesk.market_events.providers.us import UsCalendar

CALENDAR = UsCalendar()


def days(text: str, year: int) -> set[date]:
    return {date(year, int(item[:2]), int(item[2:])) for item in text.split()}


def table(text: str) -> dict[int, set[date]]:
    return {int(line[:4]): days(line[5:], int(line[:4])) for line in text.strip().splitlines()}


def weekdays(year: int) -> list[date]:
    every = (date(year, 1, 1) + timedelta(days=number) for number in range(366))
    return [day for day in every if day.year == year and day.weekday() < 5]


def ours(year: int) -> tuple[set[date], set[date]]:
    sessions = {day: CALENDAR.session(day) for day in weekdays(year)}
    closed = {day for day, session in sessions.items() if session is None}
    early = {d for d, s in sessions.items() if s and s.closes - s.opens == timedelta(hours=3.5)}
    full = {d for d, s in sessions.items() if s and s.closes - s.opens == timedelta(hours=6.5)}
    assert len(closed) + len(early) + len(full) == len(sessions)
    return closed, early


@pytest.mark.parametrize("year", PUBLISHED)
def test_the_calendar_matches_the_tables_of_the_exchange(year: int) -> None:
    closed, early = PUBLISHED[year]
    extra = {date(2025, 1, 9)} if year == 2025 else set()  # announced later: day of mourning
    assert ours(year) == (days(closed, year) | extra, days(early, year))


@pytest.mark.parametrize("year", range(2000, 2027))
def test_past_years_match_an_independent_calendar(year: int) -> None:
    assert ours(year) == (table(CLOSED)[year], table(EARLY)[year])


@pytest.mark.parametrize(
    ("day", "opens", "closes"),
    [
        (date(2026, 3, 6), "14:30", "21:00"),  # the Friday before clocks go forward
        (date(2026, 3, 9), "13:30", "20:00"),
        (date(2026, 10, 30), "13:30", "20:00"),  # the Friday before clocks go back
        (date(2026, 11, 2), "14:30", "21:00"),
        (date(2026, 11, 27), "14:30", "18:00"),  # half day
        (date(2028, 7, 3), "13:30", "17:00"),  # half day in summer
    ],
)
def test_daylight_saving_and_half_days(day: date, opens: str, closes: str) -> None:
    session = CALENDAR.session(day)
    assert session is not None
    assert (f"{session.opens:%H:%M}", f"{session.closes:%H:%M}") == (opens, closes)
    assert session.opens.tzinfo is UTC


def test_years_without_a_known_table_are_refused() -> None:
    for day in (date(1999, 12, 31), date(2030, 1, 2)):
        with pytest.raises(CalendarError):
            CALENDAR.session(day)


def test_sessions_in_a_period_and_the_next_one() -> None:
    start, end = datetime(2026, 12, 23, tzinfo=UTC), datetime(2026, 12, 29, tzinfo=UTC)
    assert [session.day.day for session in CALENDAR.sessions(start, end)] == [23, 24, 28]
    christmas_eve = CALENDAR.sessions(start, end)[1]
    assert CALENDAR.sessions(christmas_eve.opens, christmas_eve.opens) == []
    assert CALENDAR.sessions(christmas_eve.opens, christmas_eve.closes) == [christmas_eve]
    assert CALENDAR.next_session(christmas_eve.opens).day == date(2026, 12, 28)
    assert CALENDAR.next_session(christmas_eve.opens - timedelta(seconds=1)) == christmas_eve


def test_the_market_is_open_from_the_start_until_just_before_the_close() -> None:
    session = CALENDAR.session(date(2026, 12, 24))
    assert session is not None
    second = timedelta(seconds=1)
    moments = [session.opens - second, session.opens, session.closes - second, session.closes]
    assert [CALENDAR.is_open(moment) for moment in moments] == [False, True, True, False]
