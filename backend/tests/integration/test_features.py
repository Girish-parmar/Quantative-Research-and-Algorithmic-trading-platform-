"""Features from stored prices, volatility and events. Cut data must give the same as the full run."""

from datetime import date, timedelta
from uuid import UUID, uuid4

import numpy as np
import pytest
from integration_helpers import add_share
from option_samples import CALENDAR, SOURCE, at, daily_prices, keep_levels, quote_day, save_daily_bars
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.features.errors import FeatureError
from quantdesk.features.models import FeatureKind, FeatureRequest, FeatureSpec, FeatureTable
from quantdesk.history.models import Adjustment, Series
from quantdesk.indicators.models import CustomKind, Draft
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.parameters.models import Space
from quantdesk.volatility.models import DayVolatility
from quantdesk.volatility.repository import VolatilityRepository

FIRST, LAST = date(2025, 1, 2), date(2025, 12, 31)
NOW = at(LAST, 17)
DAYS = [s.opens.date() for s in CALENDAR.sessions(at(FIRST, 0), NOW)]
SPECS = (
    FeatureSpec("sma", FeatureKind.INDICATOR, indicator="sma", parameters={"period": 10}),
    FeatureSpec("ema", FeatureKind.INDICATOR, indicator="ema", parameters={"period": 10}),
    FeatureSpec("upper", FeatureKind.INDICATOR, indicator="bollinger", output="upper"),
    FeatureSpec("week", FeatureKind.RETURN, bars=5),
    FeatureSpec("lagged", FeatureKind.RETURN, bars=1, lag=2),
    FeatureSpec("hv", FeatureKind.HISTORICAL_VOLATILITY, bars=20),
    FeatureSpec("iv", FeatureKind.IMPLIED_VOLATILITY),
    FeatureSpec("earnings", FeatureKind.DAYS_TO_EARNINGS),
)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


@pytest.fixture
async def share(container: Container) -> UUID:
    found = await add_share(container)
    prices = daily_prices(len(DAYS))
    for row in prices[200:]:
        row[:] = [price / 2 for price in row]
    await save_daily_bars(container, found, at(FIRST, 0), NOW, prices)
    events = [
        (EventKind.SPLIT, at(DAYS[200], 9, 30), at(DAYS[150], 9)),
        (EventKind.EARNINGS, at(DAYS[100], 8), at(DAYS[70], 9)),
        (EventKind.EARNINGS, at(DAYS[160], 8), at(DAYS[120], 9)),
    ]
    for kind, starts, known in events:
        event = NewEvent(kind, found, starts, None, known, "sample", "made up")
        await container.market_events.record(event, by=uuid4())
    await keep_levels(container, found, {day: 0.2 + 0.001 * i for i, day in enumerate(DAYS[:240])})
    async with container.database.transaction() as session:  # a correction that came five days later
        q = quote_day(found, DAYS[50], 100, (), at(DAYS[55], 10))
        fixed = DayVolatility(
            found, DAYS[50], q.quoted_at, q.available_at, q.underlying_price, 0.04, 0.01, SOURCE, 0.99, "", ()
        )
        await VolatilityRepository(session).add(fixed)
    return found


def request(share: UUID, specs: tuple[FeatureSpec, ...] = SPECS) -> FeatureRequest:
    series = Series(share, Timeframe.D1, SOURCE, Adjustment.RAW)
    return FeatureRequest(series, at(FIRST, 0), specs)


def column(table: FeatureTable, name: str) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
    return table.values[:, table.names.index(name)]


async def test_cut_data_gives_the_same_as_the_full_run(container: Container, share: UUID) -> None:
    full = await container.features.build(request(share), as_of=NOW)
    assert len(full.known_at) == len(DAYS)
    for number in (5, 30, 49, 50, 54, 55, 99, 149, 151, 199, 200, 215, 248):
        moment = full.known_at[number]
        cut = await container.features.build(request(share), as_of=moment)
        assert cut.known_at == full.known_at[: number + 1]
        np.testing.assert_array_equal(cut.values, full.values[: number + 1], err_msg=str(number))
    assert await container.features.check(request(share), as_of=NOW) == []


async def test_each_value_is_what_was_known_that_evening(container: Container, share: UUID) -> None:
    table = await container.features.build(request(share), as_of=NOW)
    iv, earnings, week = (column(table, name) for name in ("iv", "earnings", "week"))
    assert iv[50] == pytest.approx(0.25)  # not the correction that came later
    assert iv[54] == pytest.approx(0.254)
    assert iv[240] == pytest.approx(0.2 + 0.239)  # one day late is allowed
    assert np.isnan(iv[241:]).all()  # older is not
    assert np.isnan(earnings[:70]).all()  # not announced yet
    assert earnings[99] == pytest.approx((at(DAYS[100], 8) - at(DAYS[99], 16)) / timedelta(days=1))
    assert np.isnan(earnings[161:]).all()
    assert np.isnan(week[200:205]).all()  # never across a split
    assert np.isnan(column(table, "sma")[200:209]).all()
    assert np.abs(week[~np.isnan(week)]).max() < 0.3
    assert np.isnan(column(table, "lagged")[:3]).all()
    plain = await container.features.build(
        request(share, (FeatureSpec("one", FeatureKind.RETURN, bars=1),)), as_of=NOW
    )
    np.testing.assert_array_equal(column(table, "lagged")[3:200], column(plain, "one")[1:198])


async def test_the_finder_catches_a_feature_that_passed_the_first_check(
    container: Container, share: UUID
) -> None:
    """This code cheats only when it sees many bars, so the short sample did not show it."""
    code = """def compute(bars, p):
    return {"value": bars.close / (bars.close.max() if len(bars.close) > 1000 or bars.time[0] > 1.7e9 else 1)}
"""
    draft = Draft("sneaky", CustomKind.PYTHON, code, Space(()), ("value",), 1)
    await container.indicators.save(draft, by=uuid4())
    specs = (*SPECS[:2], FeatureSpec("sneaky", FeatureKind.INDICATOR, indicator="sneaky"))
    leaks = await container.features.check(request(share, specs), as_of=NOW)
    assert {leak.feature for leak in leaks} == {"sneaky"}


async def test_wrong_requests_are_refused(container: Container, share: UUID) -> None:
    wrong = [
        (),
        (SPECS[0], SPECS[0]),
        (FeatureSpec("x", FeatureKind.INDICATOR, indicator="nothing"),),
        (FeatureSpec("x", FeatureKind.INDICATOR, indicator="sma", output="upper"),),
    ]
    for specs in wrong:
        with pytest.raises((FeatureError, Exception), match=r"INPUT"):
            await container.features.build(request(share, specs), as_of=NOW)
    with pytest.raises(FeatureError):
        await container.features.build(request(share), as_of=NOW + timedelta(days=1))
    hourly = FeatureRequest(Series(share, Timeframe.H1, SOURCE, Adjustment.RAW), at(FIRST, 0), (SPECS[5],))
    with pytest.raises(FeatureError, match="daily"):
        await container.features.build(hourly, as_of=NOW)
    for bad in ({"bars": 0}, {"lag": -1}, {"name": "A b"}):
        with pytest.raises(FeatureError):
            FeatureSpec(**({"name": "x", "kind": FeatureKind.RETURN, "bars": 1} | bad))  # type: ignore[arg-type]


async def test_a_saved_set_never_changes(container: Container) -> None:
    service, owner = container.features, uuid4()
    first = await service.save("base", SPECS, by=owner)
    assert (first.version, first.specs) == (1, SPECS)
    assert (await service.save("base", SPECS, by=owner)).id == first.id  # sent twice
    second = await service.save("base", SPECS[:2], by=owner)
    assert second.version == 2
    assert await service.get(first.id) == first
    with pytest.raises(FeatureError):
        await service.get(uuid4())
    async with container.database.transaction() as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("DELETE FROM feature_sets"))
