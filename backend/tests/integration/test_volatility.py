"""Option quotes in, volatility out, with the real database."""

import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import numpy as np
import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import (
    CALENDAR,
    SOURCE,
    add_options,
    at,
    daily_prices,
    keep_levels,
    option,
    quote_day,
    quotes_at,
    save_daily_bars,
)

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.history.models import Adjustment
from quantdesk.instruments.models import Right, Source
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.volatility.errors import VolatilityError
from quantdesk.volatility.models import Quality, Reading, VolatilityReport

FIRST, LAST = date(2024, 1, 2), date(2026, 2, 27)
NOW = at(LAST, 17)
EXPIRIES = [date(2026, 1, 16), date(2026, 2, 20), date(2026, 3, 20), date(2026, 4, 17)]
STRIKES = [90, 95, 100, 105, 110]


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


@pytest.fixture
async def share(container: Container) -> UUID:
    return await add_share(container)


async def report(container: Container, share: UUID, as_of: datetime = NOW) -> VolatilityReport:
    return await container.volatility.report(share, SOURCE, Adjustment.RAW, as_of=as_of)


async def test_a_saved_day_gives_back_its_volatility(container: Container, share: UUID) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    moment = at(LAST, 15, 45)
    quotes = quotes_at(options, moment, 101, lambda o: 0.25 + (100 - float(o.strike or 0)) * 0.001)
    saved = await container.volatility.record(quote_day(share, LAST, 101, quotes))
    assert saved.implied_volatility == pytest.approx(0.249, abs=0.001)
    assert await container.volatility.record(quote_day(share, LAST, 101, quotes)) == saved  # sent twice
    found = await container.volatility.day(share, LAST, as_of=NOW)
    assert found == saved
    by_id = {contract.option_id: contract for contract in saved.contracts}
    assert set(by_id) == {quote.option_id for quote in quotes}
    for item in options:
        if item.id in by_id and item.strike in (D(100), D(105)):
            assert by_id[item.id].implied_volatility == pytest.approx(
                0.25 + (100 - float(item.strike)) * 0.001, abs=0.001
            )
            assert ((by_id[item.id].delta or 0) > 0) is (item.right is Right.CALL)


async def test_bad_quotes_give_no_value_and_say_why(container: Container, share: UUID) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    good = quotes_at(options, at(LAST, 15, 45), 101, lambda _: 0.25)
    damaged = {
        "missing": tuple(replace(quote, bid=None) for quote in good),
        "crossed": tuple(replace(quote, bid=quote.ask, ask=quote.bid) for quote in good),
        "zero": tuple(replace(quote, bid=D(0)) for quote in good),
        "wide": tuple(replace(quote, ask=(quote.ask or D(0)) * 3) for quote in good),
    }
    for minute, (word, quotes) in enumerate(damaged.items()):
        day = quote_day(share, LAST, 101, quotes, at(LAST, 15, 50 + minute))
        saved = await container.volatility.record(day)
        assert saved.implied_volatility is None
        assert saved.problem
        assert all(c.implied_volatility is None and c.delta is None for c in saved.contracts), word
        assert any(word in c.problem for c in saved.contracts)
    today = (await report(container, share)).implied
    assert (today.value, today.signal, today.quality) == (None, None, Quality.NONE)
    assert today.reason


async def test_a_value_cannot_be_used_before_it_was_known(container: Container, share: UUID) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    quotes = quotes_at(options, at(LAST, 15, 45), 101, lambda _: 0.25)
    await container.volatility.record(quote_day(share, LAST, 101, quotes, at(LAST, 16, 30)))
    assert await container.volatility.day(share, LAST, as_of=at(LAST, 16, 29)) is None
    assert await container.volatility.day(share, LAST, as_of=at(LAST, 16, 30)) is not None
    assert await container.volatility.levels(share, FIRST, LAST, as_of=at(LAST, 16, 29)) == {}
    later = quotes_at(options, at(LAST, 15, 45), 101, lambda _: 0.40)  # a correction
    await container.volatility.record(quote_day(share, LAST, 101, later, at(LAST, 16, 45)))
    early = await container.volatility.day(share, LAST, as_of=at(LAST, 16, 40))
    newest = await container.volatility.day(share, LAST, as_of=NOW)
    levels = await container.volatility.levels(share, FIRST, LAST, as_of=at(LAST, 16, 40))
    assert levels[LAST].value == pytest.approx(0.25, abs=0.001)
    assert early is not None
    assert newest is not None
    assert (early.implied_volatility, newest.implied_volatility) == pytest.approx((0.25, 0.40), abs=0.001)


async def test_wrong_days_are_refused(container: Container, share: UUID) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    quotes = quotes_at(options, at(LAST, 15, 45), 101, lambda _: 0.25)
    good = quote_day(share, LAST, 101, quotes)
    sunday = date(2026, 2, 22)
    early = good.quoted_at - timedelta(minutes=1)
    wrong: list[dict[str, object]] = [
        {"quoted_at": at(sunday, 15), "available_at": at(sunday, 15)},
        {"available_at": NOW + timedelta(minutes=1)},
        {"available_at": early},
        {"quoted_at": at(LAST, 8), "available_at": at(LAST, 8)},
        {"underlying_price": D(0)},
        {"rate": 4.0},  # 400%: someone wrote percent
        {"dividend_yield": float("nan")},
        {"quotes": ()},
        {"quotes": (quotes[0], quotes[0])},
        {"quotes": (replace(quotes[0], option_id=uuid4()),)},
        {"underlying_id": options[0].id},
        {"source": " "},
    ]
    for change in wrong:
        with pytest.raises(VolatilityError):
            await container.volatility.record(replace(good, **change))  # type: ignore[arg-type]


async def test_an_adjusted_contract_has_no_volatility(container: Container, share: UUID) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    odd = option(share, "ACME1", EXPIRIES[2], D(100), Right.CALL, adjusted=True)
    await container.instruments.add(odd, {Source.ALPACA: odd.symbol})
    quotes = quotes_at([*options, odd], at(LAST, 15, 45), 101, lambda _: 0.25)
    saved = await container.volatility.record(quote_day(share, LAST, 101, quotes))
    (found,) = [c for c in saved.contracts if c.option_id == odd.id]
    assert (found.implied_volatility, found.delta) == (None, None)
    assert "adjusted" in found.problem


def trading_days() -> list[date]:
    return [s.opens.date() for s in CALENDAR.sessions(at(FIRST, 0), NOW)]


async def test_the_report(container: Container, share: UUID) -> None:
    days = trading_days()
    await save_daily_bars(container, share, at(FIRST, 0), NOW, daily_prices(len(days)))
    random = np.random.default_rng(2)
    levels = dict(zip(days[-330:], 0.2 + 0.01 * random.standard_normal(330).clip(-2, 2), strict=True))
    levels |= {days[-6]: 0.36, days[-1]: 0.30}
    await keep_levels(container, share, levels)
    await container.market_events.record(
        NewEvent(EventKind.EARNINGS, share, at(date(2026, 1, 15), 8), None, at(days[0], 9), "sample", "Q4"),
        by=uuid4(),
    )
    found = await report(container, share)
    assert found.implied.value == pytest.approx(0.30)
    assert found.historical.value == pytest.approx(0.2, rel=0.4)
    assert found.forecast.value == pytest.approx(0.2, rel=0.3)
    assert found.historical.sample_size == 20
    frv = found.forecast.value or 0
    premium = found.risk_premium
    assert premium.value == pytest.approx(0.30**2 - frv**2)
    assert (premium.signal, premium.details["reading"]) == (-1, Reading.EXPENSIVE_COOLING)
    assert premium.details["percentile"] == pytest.approx(1, abs=0.01)
    assert premium.sample_size == 252
    assert (found.change.value or 0) < -1
    assert found.place is not None
    assert found.place.count == 252
    assert found.place.percentile == pytest.approx(251 / 252)  # today is not counted
    assert set(found.rivals.errors) == {"har", "garch", "last_month"}
    assert found.implied.as_of == NOW
    assert found.implied.available_at == at(LAST, 15, 45)
    assert found.implied.delayed is False
    assert SOURCE in found.implied.source


async def test_a_fall_after_earnings_is_marked(container: Container, share: UUID) -> None:
    days = trading_days()
    await save_daily_bars(container, share, at(FIRST, 0), NOW, daily_prices(len(days)))
    levels = {day: 0.2 + 0.01 * (index % 3) for index, day in enumerate(days[-330:])}
    levels |= {days[-6]: 0.5, days[-1]: 0.35}
    await keep_levels(container, share, levels)
    assert (await report(container, share)).risk_premium.details["reading"] == Reading.EVENT_UNKNOWN
    await container.market_events.record(
        NewEvent(EventKind.EARNINGS, share, at(days[-3], 8), None, at(days[0], 9), "sample", "Q4"),
        by=uuid4(),
    )
    marked = (await report(container, share)).risk_premium
    assert marked.details["reading"] == Reading.EVENT_PASSED
    assert marked.signal is None
    assert marked.value is not None


async def test_old_or_missing_input_gives_no_signal(
    container: Container, share: UUID, clock: SimulatedClock
) -> None:
    nothing = await report(container, share)
    for item in nothing.measures:
        assert (item.value, item.signal, item.quality) == (None, None, Quality.NONE)
        assert item.reason
    days = trading_days()
    await save_daily_bars(container, share, at(FIRST, 0), NOW, daily_prices(len(days)))
    await keep_levels(container, share, {day: 0.2 + 0.01 * (i % 3) for i, day in enumerate(days[-330:-1])})
    one_behind = await report(container, share)
    assert one_behind.implied.value is not None
    assert one_behind.implied.delayed is True
    clock.advance(timedelta(days=4))
    stale = await report(container, share, clock.now())
    assert (stale.implied.value, stale.risk_premium.signal) == (None, None)
    assert "old" in stale.implied.reason
    assert "old" in stale.historical.reason


async def test_a_split_in_raw_prices_gives_no_historical_value(container: Container, share: UUID) -> None:
    days = trading_days()
    prices = daily_prices(len(days))
    for row in prices[-10:]:
        row[:] = [price / 2 for price in row]
    await save_daily_bars(container, share, at(FIRST, 0), NOW, prices)
    await container.market_events.record(
        NewEvent(EventKind.SPLIT, share, at(days[-10], 9, 30), None, at(days[0], 9), "sample", "2 for 1"),
        by=uuid4(),
    )
    found = await report(container, share)
    assert (found.historical.value, found.forecast.value) == (None, None)
    assert "split" in found.historical.reason


async def test_results_do_not_change_when_later_data_is_added(container: Container, share: UUID) -> None:
    days = trading_days()
    await save_daily_bars(container, share, at(FIRST, 0), NOW, daily_prices(len(days)))
    await keep_levels(container, share, {day: 0.2 + 0.01 * (i % 7) for i, day in enumerate(days[-330:-40])})
    moment = at(days[-41], 17)
    before = await report(container, share, moment)
    await keep_levels(container, share, {day: 0.9 for day in days[-40:]})
    assert await report(container, share, moment) == before


async def test_the_routes(container: Container, share: UUID) -> None:
    app = create_app(container)
    options = await add_options(container, share, EXPIRIES, STRIKES)
    quotes = quotes_at(options, at(LAST, 15, 45), 101, lambda _: 0.25)
    body = {
        "underlying_id": str(share),
        "quoted_at": at(LAST, 15, 45).isoformat(),
        "available_at": at(LAST, 15, 45).isoformat(),
        "underlying_price": "101",
        "rate": 0.04,
        "dividend_yield": 0.01,
        "source": SOURCE,
        "quotes": [{"option_id": str(q.option_id), "bid": str(q.bid), "ask": str(q.ask)} for q in quotes[:1]],
    }
    async with browser(app) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        reply = await client.post("/api/v1/analytics/volatility/quotes", json=body)
        assert reply.status_code == 200, reply.text
        assert reply.json()["implied_volatility"] is None  # one option is not enough
        assert "both sides" in reply.json()["problem"]
        assert (reply.json()["contracts"], reply.json()["without_value"]) == (1, 0)
        await container.volatility.record(quote_day(share, LAST, 101, quotes, at(LAST, 16)))
        found = await client.get(f"/api/v1/analytics/volatility/{share}?source={SOURCE}")
        assert found.status_code == 200, found.text
        data = found.json()
        assert data["implied"]["value"] == pytest.approx(0.25, abs=0.001)
        for name in ("implied", "historical", "forecast", "risk_premium", "change"):
            assert {"value", "signal", "as_of", "available_at", "source", "delayed", "quality"} < set(
                data[name]
            )
        assert data["historical"]["value"] is None
        assert re.search("price", data["historical"]["reason"])
        assert data["research_only"] is True
        future = f"/api/v1/analytics/volatility/{share}?source={SOURCE}&as_of=2030-01-01T00:00:00Z"
        assert (await client.get(future)).status_code == 422
        bad = await client.post("/api/v1/analytics/volatility/quotes", json=body | {"rate": 4})
        assert bad.status_code == 422


async def test_the_history_has_every_trading_day_and_a_missing_one_stays_empty(
    container: Container, share: UUID, clock: SimulatedClock
) -> None:
    friday, thursday, wednesday = LAST, date(2026, 2, 26), date(2026, 2, 25)
    await keep_levels(container, share, {friday: 0.21, wednesday: 0.19})
    found = await container.volatility.history(share, days=10, as_of=NOW)
    days = dict(found)
    assert [day for day, _ in found] == sorted(days)
    three = [days[day] for day in (wednesday, thursday, friday)]
    assert [level and level.value for level in three] == [0.19, None, 0.21]
    assert date(2026, 2, 22) not in days  # a Sunday
    early = await container.volatility.history(share, days=10, as_of=at(LAST, 12))
    assert early[-1][0] == thursday  # the day is not over
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Vera", Role.VIEWER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        rows = (await client.get(f"/api/v1/analytics/volatility/{share}/history?days=10")).json()
    assert len(rows) == len(found)
    assert rows[-2] == {"day": "2026-02-26", "value": None, "source": None, "available_at": None}
    assert (rows[-1]["value"], rows[-1]["source"]) == (0.21, SOURCE)
