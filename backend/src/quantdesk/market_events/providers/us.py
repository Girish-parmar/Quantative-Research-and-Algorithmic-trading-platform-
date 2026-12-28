"""US trading days, trading halts and the short-sale rule.

Sources, checked on 2026-12-26:
- Hours and holidays: https://www.nyse.com/trade/hours-calendars
- Short-sale rule (Rule 201): https://www.ecfr.gov/current/title-17/section-242.201
- Halts: https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from uuid import UUID
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from quantdesk.core.domain import Session
from quantdesk.market_events.errors import CalendarError, FeedError
from quantdesk.market_events.models import EventKind, HaltNotice, NewEvent

NEW_YORK = ZoneInfo("America/New_York")
FIRST_YEAR, LAST_YEAR = 2000, 2029
"""The exchange has published its holidays up to 2029. Add later years when they are published."""

_OPEN, _CLOSE, _EARLY_CLOSE = time(9, 30), time(16), time(13)
_DAY = timedelta(days=1)
_MONDAY, _THURSDAY, _FRIDAY, _SATURDAY, _SUNDAY = 0, 3, 4, 5, 6
_FIRST_JUNETEENTH = 2022

_ONE_TIME_CLOSED = frozenset(
    {
        *(date(2001, 9, day) for day in (11, 12, 13, 14)),
        date(2004, 6, 11),
        date(2007, 1, 2),
        date(2012, 10, 29),
        date(2012, 10, 30),
        date(2018, 12, 5),
        date(2025, 1, 9),
    }
)
_ONE_TIME_EARLY = frozenset({date(2002, 7, 5), date(2003, 12, 26)})
_ONE_TIME_FULL = frozenset({date(2002, 7, 3)})


def _nth(year: int, month: int, weekday: int, number: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (number - 1))


def _good_friday(year: int) -> date:
    """Two days before Easter, by the usual church calculation for the Gregorian calendar."""
    golden, century, rest = year % 19, year // 100, year % 100
    moon = (19 * golden + century - century // 4 - (century - (century + 8) // 25 + 1) // 3 + 15) % 30
    week = (32 + 2 * (century % 4) + 2 * (rest // 4) - moon - rest % 4) % 7
    late = (golden + 11 * moon + 22 * week) // 451
    month, day = divmod(moon + week - 7 * late + 114, 31)
    return date(year, month, day + 1) - 2 * _DAY


def _observed(day: date) -> date:
    return {_SATURDAY: day - _DAY, _SUNDAY: day + _DAY}.get(day.weekday(), day)


@lru_cache
def _closed(year: int) -> frozenset[date]:
    new_year = date(year, 1, 1)
    days = {
        # A New Year's Day on a Saturday is not moved, because Friday belongs to the old year.
        new_year if new_year.weekday() == _SATURDAY else _observed(new_year),
        _nth(year, 1, _MONDAY, 3),
        _nth(year, 2, _MONDAY, 3),
        _good_friday(year),
        _nth(year, 6, _MONDAY, 1) - 7 * _DAY,  # the last Monday of May
        _observed(date(year, 7, 4)),
        _nth(year, 9, _MONDAY, 1),
        _nth(year, 11, _THURSDAY, 4),
        _observed(date(year, 12, 25)),
    }
    if year >= _FIRST_JUNETEENTH:
        days.add(_observed(date(year, 6, 19)))
    return frozenset(days) | _ONE_TIME_CLOSED


@lru_cache
def _closes_early(year: int) -> frozenset[date]:
    days = {_nth(year, 11, _THURSDAY, 4) + _DAY}
    days |= {day for day in (date(year, 7, 3), date(year, 12, 24)) if day.weekday() < _FRIDAY}
    return frozenset(days) - _ONE_TIME_FULL | _ONE_TIME_EARLY


class UsCalendar:
    """Regular hours of US shares, funds and their options. Not for futures."""

    def session(self, day: date) -> Session | None:
        if not FIRST_YEAR <= day.year <= LAST_YEAR:
            raise CalendarError(f"Trading days are known only from {FIRST_YEAR} to {LAST_YEAR}.")
        if day.weekday() >= _SATURDAY or day in _closed(day.year):
            return None
        close = _EARLY_CLOSE if day in _closes_early(day.year) else _CLOSE
        opens, closes = (datetime.combine(day, at, NEW_YORK).astimezone(UTC) for at in (_OPEN, close))
        return Session(day, opens, closes)

    def sessions(self, start: datetime, end: datetime) -> list[Session]:
        """The days that open in this period. The start is included, the end is not."""
        day, last = start.astimezone(NEW_YORK).date(), end.astimezone(NEW_YORK).date()
        found = []
        while day <= last:
            session = self.session(day)
            if session is not None and start <= session.opens < end:
                found.append(session)
            day += _DAY
        return found

    def next_session(self, after: datetime) -> Session:
        day = after.astimezone(NEW_YORK).date()
        while (session := self.session(day)) is None or session.opens <= after:
            day += _DAY
        return session

    def is_open(self, moment: datetime) -> bool:
        session = self.session(moment.astimezone(NEW_YORK).date())
        return session is not None and session.opens <= moment < session.closes


_FALL = Decimal("0.90")


def short_sale_restriction(
    instrument_id: UUID, previous_close: Decimal, price: Decimal, seen_at: datetime, calendar: UsCalendar
) -> NewEvent | None:
    """Rule 201: a share that falls 10% from its last close is limited today and the next trading day."""
    if price > previous_close * _FALL or not calendar.is_open(seen_at):
        return None
    ends = calendar.next_session(seen_at).closes
    title = "Short sales only above the best bid"
    return NewEvent(EventKind.SHORT_SALE, instrument_id, seen_at, ends, seen_at, "SEC Rule 201", title)


_NAMES = {"ndaq": "http://www.nasdaqtrader.com/"}


def parse_halts(text: str) -> list[HaltNotice]:
    """Read the exchange's list of halts. Anything unclear is an error, never an empty list."""
    try:
        if "<!DOCTYPE" in text:
            raise FeedError("The list of trading halts has an unexpected format.")
        root = ElementTree.fromstring(text)  # noqa: S314 - definitions are refused above
        if root.tag != "rss" or root.find("channel") is None:
            raise FeedError("The list of trading halts has an unexpected format.")
        return [_halt(item) for item in root.iter("item")]
    except (ElementTree.ParseError, ValueError) as error:
        raise FeedError("The list of trading halts could not be read.") from error


def _halt(item: ElementTree.Element) -> HaltNotice:
    def field(name: str) -> str:
        return (item.findtext(f"ndaq:{name}", "", _NAMES) or "").strip()

    def moment(day: str, at: str) -> datetime:
        local = datetime.strptime(field(day), "%m/%d/%Y").replace(tzinfo=NEW_YORK)
        return datetime.combine(local, time.fromisoformat(field(at)), NEW_YORK).astimezone(UTC)

    if not field("IssueSymbol"):
        raise ValueError("a halt without a symbol")
    resumes = moment("ResumptionDate", "ResumptionTradeTime") if field("ResumptionTradeTime") else None
    halted = moment("HaltDate", "HaltTime")
    return HaltNotice(field("IssueSymbol"), field("ReasonCode"), halted, resumes)
