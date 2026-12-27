"""Seasonality and rotation from stored prices, through the service and the routes."""

from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import numpy as np
import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import CALENDAR, SOURCE, at, save_daily_bars

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.history.models import Adjustment
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.options_analytics.rotation import NEEDED_DAYS, Zone, rotate, zone_of

LAST = date(2026, 3, 2)
NOW = at(LAST, 18)
RAW = Adjustment.RAW


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


def days_since(first: date) -> list[date]:
    return [s.opens.date() for s in CALENDAR.sessions(at(first, 0), at(LAST, 23))]


async def save(container: Container, share: UUID, days: list[date], closes: list[float]) -> None:
    rows = [[c, c, c, c] for c in closes]
    await save_daily_bars(container, share, at(days[0], 0), at(days[-1], 23), rows)


# ---- seasonality ----


async def with_tuesdays(container: Container) -> UUID:
    """12 years in which Tuesdays rise by 0.5% more than other days. The next day is a Tuesday."""
    share, days = await add_share(container), days_since(date(2014, 1, 2))
    steps = np.random.default_rng(5).normal(0, 0.008, len(days)) + [0.005 * (d.weekday() == 1) for d in days]
    await save(container, share, days, (100 * np.exp(np.cumsum(steps))).tolist())
    return share


async def test_the_pattern_of_the_next_day_gives_the_signal(container: Container) -> None:
    share = await with_tuesdays(container)
    found = await container.options_analytics.seasonality(share, SOURCE, RAW, as_of=NOW)
    assert found.next_day == date(2026, 3, 3)
    assert found.today.signal == 1
    assert (found.today.data_day, found.today.delayed) == (LAST, False)
    assert "Tuesday" in str(found.today.details["patterns"])
    assert len(found.patterns) == 24
    assert {p.tested_together for p in found.patterns} == {24}
    early = await container.options_analytics.seasonality(share, SOURCE, RAW, as_of=at(date(2016, 1, 5), 18))
    march = next(p for p in early.patterns if p.label == "March")
    assert (march.whole.count, march.signal) == (2, None)


async def test_seasonality_without_or_with_old_prices(container: Container, clock: SimulatedClock) -> None:
    share = await add_share(container)
    empty = await container.options_analytics.seasonality(share, SOURCE, RAW, as_of=NOW)
    assert (empty.today.signal, empty.patterns) == (None, ())
    assert empty.today.reason
    days = days_since(date(2025, 1, 2))
    await save(container, share, days, [100.0 + n % 7 for n in range(len(days))])
    young = await container.options_analytics.seasonality(share, SOURCE, RAW, as_of=NOW)
    assert young.today.signal is None
    clock.advance(timedelta(days=5))
    old = await container.options_analytics.seasonality(share, SOURCE, RAW, as_of=clock.now())
    assert old.today.signal is None
    assert "old" in old.today.reason
    with pytest.raises(AnalyticsError, match="future"):
        await container.options_analytics.seasonality(
            share, SOURCE, RAW, as_of=clock.now() + timedelta(days=1)
        )


# ---- rotation ----


def turning(count: int) -> tuple[list[float], list[float]]:
    """A share that falls behind and comes back. It is cut on the day the case is complete."""
    random = np.random.default_rng(8)
    benchmark = 100 * np.exp(np.cumsum(random.normal(0.0002, 0.008, count + 400)))
    swing = 0.15 * np.sin(np.arange(count + 400) / 40)
    asset = benchmark * np.exp(swing + random.normal(0, 0.002, count + 400))
    ratio, momentum = rotate(asset, benchmark)
    zones = [zone_of(r, m) for r, m in zip(ratio, momentum, strict=True)]
    for end in range(count, count + 400):
        if zones[end - 4 : end] == [Zone.LAGGING, *[Zone.IMPROVING] * 3]:
            return asset[end - count : end].tolist(), benchmark[end - count : end].tolist()
    raise AssertionError("The sample has no such day.")


async def pair(container: Container, kind: str = "etf") -> tuple[UUID, UUID]:
    share = await add_share(container, "ACME", kind)
    benchmark = await add_share(container, "BENCH", "etf")
    days = days_since(date(2022, 6, 1))
    asset_prices, benchmark_prices = turning(len(days))
    await save(container, share, days, asset_prices)
    await save(container, benchmark, days, benchmark_prices)
    return share, benchmark


async def test_buy_at_low(container: Container) -> None:
    share, benchmark = await pair(container)
    service = container.options_analytics
    found = await service.rotation(share, benchmark, SOURCE, RAW, as_of=NOW)
    assert (found.measure.details["zone"], found.measure.signal) == (Zone.IMPROVING, 1)
    assert found.measure.data_day == LAST
    assert found.measure.sample_size >= NEEDED_DAYS
    assert [point.zone for point in found.trail[-4:]] == [Zone.LAGGING, *[Zone.IMPROVING] * 3]
    assert found.past is not None
    assert found.past.difference.count == found.past.asset.count
    assert "costs" in found.measure.reason
    # The day before, it had stayed there for only two closes.
    before = await service.rotation(share, benchmark, SOURCE, RAW, as_of=at(date(2026, 2, 27), 18))
    assert before.measure.signal == 0
    # A million shares trade each day, so an order of a billion dollars is far too large.
    huge = await service.rotation(share, benchmark, SOURCE, RAW, as_of=NOW, amount=D(10**9))
    assert huge.measure.signal == 0
    assert "daily volume" in huge.measure.reason


async def test_unknown_earnings_are_not_no_earnings(container: Container) -> None:
    share, benchmark = await pair(container, "share")
    service = container.options_analytics
    unknown = await service.rotation(share, benchmark, SOURCE, RAW, as_of=NOW)
    assert unknown.measure.signal is None
    assert "not known" in unknown.measure.reason
    soon = NewEvent(EventKind.EARNINGS, share, at(date(2026, 3, 9), 9), None, at(LAST, 10), "sample", "Q4")
    event = await container.market_events.record(soon, by=uuid4())
    close = await service.rotation(share, benchmark, SOURCE, RAW, as_of=NOW)
    assert close.measure.signal == 0
    assert "earnings" in close.measure.reason
    later = at(date(2026, 3, 9), 17)  # after the close of the fifth trading day
    await container.market_events.revise(
        event.key, by=None, source="sample", available_at=at(LAST, 11), starts_at=later
    )
    assert (await service.rotation(share, benchmark, SOURCE, RAW, as_of=NOW)).measure.signal == 1


async def test_a_split_in_raw_prices_or_too_few_days_give_no_zone(container: Container) -> None:
    share, benchmark = await pair(container)
    split = NewEvent(EventKind.SPLIT, share, at(date(2025, 6, 2), 9, 30), None, NOW, "sample", "2 for 1")
    await container.market_events.record(split, by=uuid4())
    found = await container.options_analytics.rotation(share, benchmark, SOURCE, RAW, as_of=NOW)
    assert (found.measure.value, found.measure.signal) == (None, None)
    assert "split" in found.measure.reason
    early = at(date(2023, 6, 1), 18)
    few = await container.options_analytics.rotation(share, benchmark, SOURCE, RAW, as_of=early)
    assert few.measure.signal is None
    assert str(NEEDED_DAYS) in few.measure.reason
    with pytest.raises(AnalyticsError, match="itself"):
        await container.options_analytics.rotation(share, share, SOURCE, RAW, as_of=NOW)
    with pytest.raises(AnalyticsError, match="amount"):
        await container.options_analytics.rotation(share, benchmark, SOURCE, RAW, as_of=NOW, amount=D(0))


async def test_the_routes(container: Container) -> None:
    share, benchmark = await pair(container)
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Vera", Role.VIEWER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        start = f"/api/v1/analytics/options/{share}"
        reply = await client.get(f"{start}/seasonality?source={SOURCE}")
        assert reply.status_code == 200, reply.text
        data = reply.json()
        assert data["research_only"] is True
        assert data["today"]["data_day"] == str(LAST)
        for pattern in data["patterns"]:
            assert {"whole", "first_half", "second_half", "tested_together", "passed", "signal"} < set(
                pattern
            )
            assert pattern["whole"]["count"] >= 1
        reply = await client.get(f"{start}/rotation?source={SOURCE}&benchmark_id={benchmark}")
        assert reply.status_code == 200, reply.text
        data = reply.json()
        assert data["research_only"] is True
        assert data["measure"]["details"]["zone"] == "Improving"
        assert data["trail"][-1]["day"] == str(LAST)
        assert {"asset", "benchmark", "difference"} <= set(data["past"])
        bad = await client.get(f"{start}/rotation?source={SOURCE}&benchmark_id={benchmark}&amount=-5")
        assert bad.status_code == 422
