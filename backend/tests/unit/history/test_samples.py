from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from itertools import pairwise
from statistics import mean, stdev

import pytest
from history_samples import CALENDAR

from quantdesk.core.domain import Timeframe
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import RawBar
from quantdesk.history.providers.synthetic import SAMPLES, SampleHistory
from quantdesk.history.quality import check_bars
from quantdesk.instruments.models import Kind

START, END = datetime(2026, 11, 2, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)  # with a half day
LAST = datetime(2029, 12, 31, tzinfo=UTC)
ALL = sorted(SAMPLES)


async def bars(
    symbol: str, timeframe: Timeframe, start: datetime = START, end: datetime = END
) -> tuple[RawBar, ...]:
    """A new source each time, so nothing is remembered."""
    return (await SampleHistory(CALENDAR).fetch(symbol, SAMPLES[symbol].kind, timeframe, start, end)).bars


async def test_the_prices_do_not_depend_on_what_was_asked_before() -> None:
    whole = await bars("DEMO1", Timeframe.M5)
    later = await bars("DEMO1", Timeframe.M5, START + timedelta(days=14))
    assert later
    assert whole[-len(later) :] == later
    assert whole != await bars("DEMO2", Timeframe.M5)
    noon = START + timedelta(hours=17)
    assert await bars("DEMO1", Timeframe.M5, noon) == tuple(bar for bar in whole if bar.start >= noon)


@pytest.mark.parametrize("timeframe", [t for t in Timeframe if t is not Timeframe.M1])
async def test_larger_bars_are_made_of_the_minutes(timeframe: Timeframe) -> None:
    minutes, larger = await bars("DEMO3", Timeframe.M1), await bars("DEMO3", timeframe)
    assert len(minutes) == 20 * 390 - 180  # the day after Thanksgiving has 210 minutes
    for bar in larger:
        part = [m for m in minutes if bar.start <= m.start < bar.end]
        prices = part[0].open, max(m.high for m in part), min(m.low for m in part), part[-1].close
        assert (bar.open, bar.high, bar.low, bar.close) == prices
        assert bar.volume == sum(m.volume for m in part)


@pytest.mark.parametrize("symbol", ALL)
async def test_the_checks_find_nothing_wrong_in_any_year(symbol: str) -> None:
    """Also in the years to come: every value is known already, so all of them are looked at."""
    kind = SAMPLES[symbol].kind
    first = SampleHistory(CALENDAR).first_day(kind)
    start = datetime(first.year, first.month, first.day, tzinfo=UTC)
    found = await bars(symbol, Timeframe.D1, start, LAST)
    assert check_bars(found, Timeframe.D1, kind, start, LAST, CALENDAR, LAST) == []
    assert len(found) == len(CALENDAR.sessions(start, LAST))
    assert all(D(5) < bar.low <= bar.high < D(2000) for bar in found)


@pytest.mark.parametrize("symbol", ALL)
async def test_nobody_can_forecast_them(symbol: str) -> None:
    """Yesterday says nothing about today, so no strategy may look good here except by luck.

    DEMO5 is the exception: it is there to show what passing the checks looks like.
    """
    found = await bars(symbol, Timeframe.D1, datetime(2020, 1, 2, tzinfo=UTC), LAST)
    changes = [float(b.close / a.close) - 1 for a, b in pairwise(found)]
    middle, width, count = mean(changes), stdev(changes), len(changes)
    planted = 0.45 if symbol == "DEMO5" else 0
    assert abs(middle) < 3 * width / count**0.5 / (1 - planted)
    echo = mean((a - middle) * (b - middle) for a, b in pairwise(changes)) / width**2
    assert abs(echo - planted) < 3 / count**0.5


async def test_only_the_made_up_symbols_exist() -> None:
    source = SampleHistory(CALENDAR)
    with pytest.raises(HistoryError, match="DEMO1"):
        await source.fetch("SPY", Kind.ETF, Timeframe.D1, START, END)
    assert all(symbol.startswith("DEMO") for symbol in SAMPLES)
    assert source.first_day(Kind.SHARE) == date(2020, 1, 2)
    assert source.newest(END) == END
