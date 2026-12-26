"""Alerts, and the rules for when each one is sent."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo

_REPEAT = timedelta(minutes=5)
_LONGEST_WAIT = timedelta(hours=1)
_DAY = timedelta(days=1)
_MONDAY = 0


class Severity(StrEnum):
    CRITICAL = "critical"
    """Sent at once on every channel, and repeated until someone accepts it."""
    HIGH = "high"
    """Sent on the first channel that works, after quiet hours."""
    MEDIUM = "medium"
    """In the daily summary."""
    LOW = "low"
    """In the weekly summary."""


@dataclass(frozen=True, slots=True)
class Notice:
    """What another module wants to tell people."""

    severity: Severity
    code: str
    title: str
    body: str
    trace_id: str | None = None


@dataclass(frozen=True, slots=True)
class Alert:
    """One notice for one person."""

    id: UUID
    user_id: UUID
    severity: Severity
    code: str
    title: str
    body: str
    trace_id: str | None
    created_at: datetime
    accepted_at: datetime | None


@dataclass(frozen=True, slots=True)
class Delivery:
    alert_id: UUID
    channel: str
    at: datetime
    error: str | None


@dataclass(frozen=True, slots=True)
class QuietHours:
    """The same start and end means that there are none."""

    start: time
    end: time
    time_zone: str

    def next_end(self, now: datetime) -> datetime:
        """The first end of quiet hours after `now`. Local time, so daylight saving is right."""
        local = now.astimezone(ZoneInfo(self.time_zone))
        ends = (
            datetime.combine(local.date() + days * _DAY, self.end, local.tzinfo).astimezone(UTC)
            for days in range(3)
        )
        return next(end for end in ends if end > now)

    def cover(self, now: datetime) -> bool:
        local = now.astimezone(ZoneInfo(self.time_zone)).time()
        if self.start <= self.end:
            return self.start <= local < self.end
        return local >= self.start or local < self.end


def first_due(severity: Severity, now: datetime, quiet: QuietHours) -> datetime:
    """When to send a new alert."""
    if severity is Severity.CRITICAL:
        return now
    if severity is Severity.HIGH:
        return quiet.next_end(now) if quiet.cover(now) else now
    due = quiet.next_end(now)
    if severity is Severity.LOW:
        zone = ZoneInfo(quiet.time_zone)
        while due.astimezone(zone).weekday() != _MONDAY:
            due = quiet.next_end(due)
    return due


def next_due(severity: Severity, now: datetime, *, sent: bool, attempts: int) -> datetime | None:
    """When to send it again. None means that it is finished."""
    critical = severity is Severity.CRITICAL
    if sent:
        return now + _REPEAT if critical else None
    wait = timedelta(minutes=2 ** min(attempts - 1, 10))
    return now + min(wait, _REPEAT if critical else _LONGEST_WAIT)
