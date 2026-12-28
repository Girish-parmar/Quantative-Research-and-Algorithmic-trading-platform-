"""Your own files: a header, then one line for each bar.

Daily files start with `date`, others with `time`. The time is the start of the bar.
"""

import csv
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quantdesk.core.domain import Timeframe, TradingCalendar
from quantdesk.history.errors import BadFileError
from quantdesk.history.models import RawBar

_VALUES = ["open", "high", "low", "close", "volume"]
_NUMBER = re.compile(r"-?[0-9]{1,18}(\.[0-9]{1,18})?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def read_csv(text: str, timeframe: Timeframe, time_zone: str, calendar: TradingCalendar) -> list[RawBar]:
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # a very long name is an OSError
        raise BadFileError("This time zone does not exist. Use a name such as America/New_York.") from None
    header = ["date" if timeframe is Timeframe.D1 else "time", *_VALUES]
    try:
        rows = list(csv.reader(StringIO(text.removeprefix("\ufeff"))))
    except csv.Error as error:
        raise BadFileError(f"This is not a file with prices: {error}.") from None
    if not rows or [name.strip().lower() for name in rows[0]] != header:
        raise BadFileError(f"The first line must be: {','.join(header)}")
    if len(rows) == 1:
        raise BadFileError("The file has no prices.")
    return [_read_row(row, number, timeframe, zone, calendar) for number, row in enumerate(rows[1:], 2)]


def _read_row(
    row: list[str], number: int, timeframe: Timeframe, zone: ZoneInfo, calendar: TradingCalendar
) -> RawBar:
    if len(row) != 1 + len(_VALUES):
        raise BadFileError(f"Line {number} must have {1 + len(_VALUES)} values.")
    for name, value in zip(_VALUES, row[1:], strict=True):
        if not _NUMBER.fullmatch(value.strip()):
            raise BadFileError(f"Line {number}: {name} is not a plain number such as 470.25.")
    try:
        times = (
            _day(row[0], calendar)
            if timeframe is Timeframe.D1
            else _moment(row[0], timeframe, zone, calendar)
        )
    except ValueError:
        raise BadFileError(f"Line {number}: write the date as 2024-01-31 and the time as 09:30.") from None
    if times is None:
        raise BadFileError(f"Line {number}: the market was closed at {row[0]}.")
    return RawBar(*times, *(Decimal(value.strip()) for value in row[1:]))


def _day(text: str, calendar: TradingCalendar) -> tuple[datetime, datetime] | None:
    if not _DATE.fullmatch(text):
        raise ValueError("not a date")
    session = calendar.session(date.fromisoformat(text))
    return (session.opens, session.closes) if session else None


def _moment(
    text: str, timeframe: Timeframe, zone: ZoneInfo, calendar: TradingCalendar
) -> tuple[datetime, datetime] | None:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    moment = moment.astimezone(UTC)
    for day in {moment.date(), moment.astimezone(zone).date()}:
        session = calendar.session(day)
        times = session.bar_at(moment, timeframe) if session else None
        if times:
            return moment, times[1]
    return None
