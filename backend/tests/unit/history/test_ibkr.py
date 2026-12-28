"""The bars are objects of IBKR's own Python library, as it gives them. No connection is used."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from history_samples import CALENDAR
from ib_async import BarData, Contract
from ib_async.wrapper import RequestError

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment
from quantdesk.history.providers.ibkr import IbkrHistory
from quantdesk.instruments.models import Kind

START, END = datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 5, tzinfo=UTC)
NO_DATA = "Historical Market Data Service error message:HMDS query returned no data: SPY@SMART Trades"
PACING = "Historical Market Data Service error message:Historical data request pacing violation"


def bar(moment: date | datetime, price: str = "470.25") -> BarData:
    value = D(price)
    return BarData(moment, value, value, value, value, D(1200), value, 5)


class Gateway:
    """Stands in for the connection to IB Gateway."""

    def __init__(self, *answers: list[BarData] | Exception) -> None:
        self.clock = SimulatedClock(datetime(2024, 6, 3, 15, tzinfo=UTC))
        self.answers = list(answers)
        self.asked: list[tuple[datetime, tuple[object, ...]]] = []
        self.RaiseRequestErrors = False

    async def reqHistoricalDataAsync(
        self, contract: Contract, *details: object, timeout: float = 60
    ) -> list[BarData]:
        assert self.RaiseRequestErrors  # otherwise the library turns an error into an empty answer
        assert timeout == 0  # and a timeout as well
        self.asked.append((self.clock.now(), (contract.conId, *details)))
        answer = self.answers.pop(0) if self.answers else []
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(self, seconds: float) -> None:
        self.clock.advance(timedelta(seconds=seconds))

    @property
    def provider(self) -> IbkrHistory:
        return IbkrHistory(self, CALENDAR, self.clock, self.sleep)


async def test_daily_bars_get_the_hours_of_their_trading_day() -> None:
    gateway = Gateway([bar(date(2024, 1, 2)), bar(date(2024, 1, 3)), bar(date(2024, 1, 4))])
    provider = gateway.provider
    fetched = await provider.fetch("756733", Kind.ETF, Timeframe.D1, START, END)
    assert [b.start.day for b in fetched.bars] == [2, 3, 4]
    assert (fetched.bars[0].start.hour, fetched.bars[0].end.hour) == (14, 21)
    assert fetched.bars[0].volume == D(1200)
    assert provider.adjustment is Adjustment.SPLIT
    ((_, asked),) = gateway.asked
    assert asked[0] == 756733
    assert asked[3:7] == ("1 day", "TRADES", True, 2)  # regular hours only, times in UTC
    assert b"470.25" in fetched.originals[0][0]


async def test_minute_bars_are_asked_day_by_day_oldest_first() -> None:
    days = [datetime(2024, 1, day, 14, 30, tzinfo=UTC) for day in (2, 3, 4)]
    gateway = Gateway(*([bar(day)] for day in days))
    fetched = await gateway.provider.fetch("756733", Kind.ETF, Timeframe.M1, START, END)
    assert [b.start for b in fetched.bars] == days
    assert [b.end - b.start for b in fetched.bars] == [timedelta(minutes=1)] * 3
    assert [asked[1] for _, asked in gateway.asked] == [day.replace(hour=21, minute=0) for day in days]


async def test_the_pacing_rules_are_respected() -> None:
    gateway = Gateway()
    provider = gateway.provider
    end = START + timedelta(days=60)
    for _ in range(3):
        await provider.fetch("756733", Kind.ETF, Timeframe.M1, START, end)
    calls = gateway.asked
    assert len(calls) == 3 * len(CALENDAR.sessions(START, end)) > 120
    for index, (when, asked) in enumerate(calls):
        later = calls[index:]
        assert sum(t - when < timedelta(minutes=10) for t, _ in later) <= 60
        assert sum(t - when < timedelta(seconds=2) for t, _ in later) <= 5
        assert sum(t - when < timedelta(seconds=15) and other == asked for t, other in later) == 1


async def test_a_repeated_request_waits_15_seconds() -> None:
    gateway = Gateway(RequestError(1, 162, PACING), [bar(date(2024, 1, 2))])
    await gateway.provider.fetch("756733", Kind.ETF, Timeframe.D1, START, END)
    first, second = (when for when, _ in gateway.asked)
    assert second - first >= timedelta(seconds=15)


async def test_no_data_is_an_empty_period_that_the_checks_report() -> None:
    gateway = Gateway(RequestError(1, 162, NO_DATA))
    fetched = await gateway.provider.fetch("756733", Kind.ETF, Timeframe.D1, START, END)
    assert fetched.bars == ()


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        (RequestError(1, 162, PACING), ErrorCode.BROKER_RATE_LIMIT),
        (RequestError(1, 200, "No security definition has been found"), ErrorCode.BROKER_REJECTED),
        (RequestError(1, 162, "No market data permissions for ARCA STK"), ErrorCode.BROKER_REJECTED),
        (ConnectionError("Not connected"), ErrorCode.BROKER_DOWN),
        (TimeoutError(), ErrorCode.BROKER_DOWN),
    ],
)
async def test_every_other_problem_is_an_error(problem: Exception, code: ErrorCode) -> None:
    gateway = Gateway(*[problem] * 5)
    with pytest.raises(AppError) as error:
        await gateway.provider.fetch("756733", Kind.ETF, Timeframe.D1, START, END)
    assert error.value.code is code


async def test_a_price_that_is_missing_is_not_guessed() -> None:
    empty = BarData(date(2024, 1, 2))
    fetched = await Gateway([empty]).provider.fetch("756733", Kind.ETF, Timeframe.D1, START, END)
    assert fetched.bars[0].close.is_nan()  # the data checks refuse it


async def test_what_ibkr_does_not_have_is_refused() -> None:
    provider = Gateway().provider
    with pytest.raises(HistoryError):
        await provider.fetch("756733", Kind.ETF, Timeframe.H1, START, END)
    with pytest.raises(HistoryError):
        await provider.fetch("not a number", Kind.ETF, Timeframe.D1, START, END)
    assert provider.first_day(Kind.SHARE) is None
