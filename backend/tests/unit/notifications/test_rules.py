from datetime import UTC, datetime, time, timedelta

import pytest

from quantdesk.notifications.models import QuietHours, Severity, first_due, next_due

NIGHT = QuietHours(time(22), time(7), "America/New_York")
NONE = QuietHours(time(7), time(7), "America/New_York")
DAY = QuietHours(time(9), time(17), "Asia/Kolkata")


def new_york(day: int, hour: int, minute: int = 0) -> datetime:
    """January 2025: New York is five hours behind UTC."""
    return datetime(2025, 1, day, tzinfo=UTC) + timedelta(hours=hour + 5, minutes=minute)


AT_NIGHT, EARLY, NOON = new_york(6, 23), new_york(7, 6, 59), new_york(7, 12)


@pytest.mark.parametrize("now", [AT_NIGHT, EARLY, NOON])
def test_critical_alerts_ignore_quiet_hours(now: datetime) -> None:
    assert first_due(Severity.CRITICAL, now, NIGHT) == now


def test_other_urgent_alerts_wait_until_quiet_hours_end() -> None:
    morning = new_york(7, 7)
    assert first_due(Severity.HIGH, AT_NIGHT, NIGHT) == morning
    assert first_due(Severity.HIGH, EARLY, NIGHT) == morning
    assert first_due(Severity.HIGH, morning, NIGHT) == morning
    assert first_due(Severity.HIGH, NOON, NIGHT) == NOON
    assert first_due(Severity.HIGH, new_york(6, 22), NIGHT) == morning


def test_quiet_hours_use_the_persons_own_time_zone() -> None:
    assert first_due(Severity.HIGH, datetime(2025, 1, 7, 4, tzinfo=UTC), DAY) == datetime(
        2025, 1, 7, 11, 30, tzinfo=UTC
    )
    assert first_due(Severity.HIGH, AT_NIGHT, NONE) == AT_NIGHT


def test_smaller_alerts_wait_for_a_daily_or_weekly_summary() -> None:
    """7 January 2025 is a Tuesday."""
    assert first_due(Severity.MEDIUM, NOON, NIGHT) == new_york(8, 7)
    assert first_due(Severity.MEDIUM, EARLY, NIGHT) == new_york(7, 7)
    assert first_due(Severity.LOW, NOON, NIGHT) == new_york(13, 7)
    assert first_due(Severity.LOW, new_york(13, 7), NIGHT) == new_york(20, 7)


def test_quiet_hours_follow_daylight_saving() -> None:
    """The clocks in New York change on 9 March 2025."""
    assert first_due(Severity.HIGH, datetime(2025, 3, 9, 4, tzinfo=UTC), NIGHT) == datetime(
        2025, 3, 9, 11, tzinfo=UTC
    )


def test_a_critical_alert_repeats_and_others_stop_once_sent() -> None:
    assert next_due(Severity.CRITICAL, NOON, sent=True, attempts=9) == NOON + timedelta(minutes=5)
    for severity in (Severity.HIGH, Severity.MEDIUM, Severity.LOW):
        assert next_due(severity, NOON, sent=True, attempts=1) is None


def test_a_failed_alert_is_tried_again_with_longer_waits() -> None:
    waits = [next_due(Severity.HIGH, NOON, sent=False, attempts=n) for n in (1, 2, 3, 50)]
    assert waits == [NOON + timedelta(minutes=m) for m in (1, 2, 4, 60)]
    assert next_due(Severity.CRITICAL, NOON, sent=False, attempts=50) == NOON + timedelta(minutes=5)
