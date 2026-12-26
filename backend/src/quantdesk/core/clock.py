"""The only source of time. Everything is in UTC."""

from datetime import UTC, datetime, timedelta
from typing import Protocol

from quantdesk.core.errors import InputError


class ClockError(InputError, ValueError):
    """A time has no zone, or a clock was moved backwards."""


def ensure_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ClockError("the time has no time zone")
    return moment.astimezone(UTC)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    """Real time, for paper and live."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class SimulatedClock:
    """Moves only when told to, and never backwards. For backtests, replay and tests."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def move_to(self, moment: datetime) -> None:
        moment = ensure_utc(moment)
        if moment < self._now:
            raise ClockError("a clock cannot move backwards")
        self._now = moment

    def advance(self, step: timedelta) -> None:
        self.move_to(self._now + step)
