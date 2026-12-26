"""Clean sample data that the tests then damage in one way at a time."""

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal as D
from uuid import UUID

from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Finding, RawBar
from quantdesk.history.providers.synthetic import synthetic_bars
from quantdesk.market_events.providers.us import UsCalendar

SPY = UUID(int=1)
START, END = datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 13, tzinfo=UTC)
NOW = datetime(2024, 2, 1, tzinfo=UTC)
CALENDAR = UsCalendar()


def clean(timeframe: Timeframe = Timeframe.M5, seed: int = 7) -> list[RawBar]:
    return synthetic_bars(CALENDAR.sessions(START, END), timeframe, seed=seed, first_price=D("470.25"))


def names(findings: Iterable[Finding]) -> set[str]:
    return {finding.check for finding in findings}
