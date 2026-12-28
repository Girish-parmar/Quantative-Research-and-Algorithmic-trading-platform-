"""Open interest in the real database: when it is known, and the cases of the specification."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import (
    CALENDAR,
    SOURCE,
    add_options,
    at,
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
from quantdesk.instruments.models import Instrument, Right, Source
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.options_analytics.models import BuildUp, ContractDay, OpenInterestDay, OptionsReport, Trigger

MONDAY, TUESDAY = date(2026, 3, 2), date(2026, 3, 3)
FRIDAY = date(2026, 2, 27)
EXPIRIES = [date(2026, 3, 20), date(2026, 4, 17)]
STRIKES = [95, 100, 105]
DAYS = [s.opens.date() for s in CALENDAR.sessions(at(date(2026, 1, 2), 0), at(MONDAY, 23))]
NOW = at(TUESDAY, 9)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


@pytest.fixture
async def share(container: Container) -> UUID:
    return await add_share(container)


def next_morning(day: date) -> datetime:
    return at(CALENDAR.next_session(at(day, 20)).opens.date(), 8)


async def setup(container: Container, share: UUID) -> list[Instrument]:
    """Prices swing by 1% a day, and rise 2% to 102 on Monday. Each contract has 1,000 open and 100 traded."""
    options = await add_options(container, share, EXPIRIES, STRIKES)
    closes = [100.0 if index % 2 == 0 else 101.0 for index in range(len(DAYS))]
    closes[-2:] = [100.0, 102.0]
    rows = [[c, c + 0.5, c - 0.5, c] for c in closes]
    await save_daily_bars(container, share, at(DAYS[0], 0), at(MONDAY, 23), rows)
    for day in DAYS[-25:]:
        spot = closes[DAYS.index(day)]
        if day in DAYS[-3:]:
            quotes = quotes_at(options, at(day, 15, 45), spot, lambda _: 0.3)
            await container.volatility.record(quote_day(share, day, spot, quotes))
        if day != MONDAY:
            await container.options_analytics.record(interest(share, options, day))
    return options


def interest(
    share: UUID,
    options: list[Instrument],
    day: date,
    changes: dict[tuple[date, int, Right], int] | None = None,
    volume: int = 100,
) -> OpenInterestDay:
    changes = changes or {}
    contracts = tuple(
        ContractDay(o.id, changes.get((o.expiry, int(o.strike or 0), o.right), 1000), volume)  # type: ignore[arg-type]
        for o in options
    )
    return OpenInterestDay(share, day, next_morning(day), SOURCE, contracts)


async def report(container: Container, share: UUID, as_of: datetime = NOW) -> OptionsReport:
    return await container.options_analytics.report(share, SOURCE, Adjustment.RAW, as_of=as_of)


MORE_CALLS = {(e, k, Right.CALL): 1200 for e in EXPIRIES for k in STRIKES}


async def test_a_long_build_up_on_monday_is_known_on_tuesday(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    await container.options_analytics.record(interest(share, options, MONDAY, MORE_CALLS))
    found = await report(container, share)
    assert (found.calls.details["reading"], found.calls.signal) == (BuildUp.LONG_BUILD_UP, 1)
    assert found.calls.value == pytest.approx(0.2)
    assert found.calls.data_day == MONDAY
    assert found.calls.available_at == at(TUESDAY, 8)
    assert found.calls.delayed is False
    assert found.puts.details["reading"] == BuildUp.NONE
    # "Monday's value cannot be used on Monday": that evening the newest is still Friday's.
    evening = await report(container, share, at(MONDAY, 20))
    assert evening.calls.data_day == FRIDAY
    assert evening.calls.delayed is True
    assert evening.calls.details["reading"] == BuildUp.NONE
    before = await report(container, share, at(TUESDAY, 7, 59))
    assert before.calls.data_day == FRIDAY


async def test_open_interest_cannot_be_saved_as_known_on_the_same_day(
    container: Container, share: UUID
) -> None:
    options = await add_options(container, share, EXPIRIES, STRIKES)
    good = interest(share, options, MONDAY)
    wrong: list[dict[str, Any]] = [
        {"available_at": at(MONDAY, 23)},
        {"available_at": NOW + timedelta(minutes=1)},
        {"day": date(2026, 3, 1)},
        {"contracts": ()},
        {"contracts": (good.contracts[0],) * 2},
        {"contracts": (ContractDay(uuid4(), 5, 5),)},
    ]
    for change in wrong:
        with pytest.raises(AnalyticsError):
            await container.options_analytics.record(replace(good, **change))
    with pytest.raises(AnalyticsError):
        ContractDay(options[0].id, -5, 5)
    await container.options_analytics.record(good)
    await container.options_analytics.record(good)  # sent twice
    with pytest.raises(AnalyticsError, match="already saved"):
        await container.options_analytics.record(
            replace(good, contracts=(ContractDay(options[0].id, 5, 5), *good.contracts[1:]))
        )


async def test_a_pure_roll_is_no_build_up(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    roll = {(EXPIRIES[0], k, Right.CALL): 200 for k in STRIKES} | {
        (EXPIRIES[1], k, Right.CALL): 1800 for k in STRIKES
    }
    await container.options_analytics.record(interest(share, options, MONDAY, roll))
    found = await report(container, share)
    assert (found.calls.details["reading"], found.calls.signal) == (BuildUp.NONE, 0)
    assert found.trigger.details["reading"] == Trigger.ROLL


async def test_a_delta_change_alone_gives_zero(container: Container, share: UUID) -> None:
    """The price rose 2% on Monday, so every delta changed. The positions did not."""
    options = await setup(container, share)
    await container.options_analytics.record(interest(share, options, MONDAY))
    found = await report(container, share)
    for side in (found.calls, found.puts):
        assert (side.value, side.signal, side.details["risk_change"]) == (0, 0, 0)


async def test_risk_is_weighted_with_the_delta_of_the_day_before(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    await container.options_analytics.record(
        interest(share, options, MONDAY, {(EXPIRIES[0], 105, Right.CALL): 3000})
    )
    friday = await container.volatility.day(share, FRIDAY, as_of=NOW)
    assert friday is not None
    deltas = {c.option_id: abs(c.delta or 0) for c in friday.contracts}
    calls = {(o.expiry, o.strike): deltas[o.id] for o in options if o.right is Right.CALL}
    found = (await report(container, share)).calls
    expected = 2 * calls[EXPIRIES[0], D(105)] / sum(calls.values())
    assert found.details["risk_change"] == pytest.approx(expected, rel=1e-9)
    assert found.value == pytest.approx(2 / 6)


async def test_a_split_day_gives_no_signal(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    split = NewEvent(EventKind.SPLIT, share, at(MONDAY, 9, 30), None, at(FRIDAY, 9), "sample", "2 for 1")
    await container.market_events.record(split, by=uuid4())
    await container.options_analytics.record(interest(share, options, MONDAY, MORE_CALLS))
    found = await report(container, share)
    assert found.calls.signal is None
    assert "split" in found.calls.reason


async def test_a_contract_adjustment_gives_no_signal(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    odd = option(share, "ACME1", EXPIRIES[0], D(100), Right.CALL, adjusted=True, valid_from=at(MONDAY, 9))
    await container.instruments.add(odd, {Source.ALPACA: odd.symbol})
    await container.options_analytics.record(interest(share, options, MONDAY, MORE_CALLS))
    found = await report(container, share)
    assert found.calls.signal is None
    assert "adjusted" in found.calls.reason


async def test_expired_contracts_are_removed_from_both_days(container: Container, share: UUID) -> None:
    old = await add_options(container, share, [MONDAY], STRIKES)
    options = await setup(container, share)
    friday = interest(share, [*options, *old], FRIDAY)
    await container.options_analytics.record(replace(friday, available_at=at(MONDAY, 9)))
    gone = {(MONDAY, k, r): 0 for k in STRIKES for r in Right}
    await container.options_analytics.record(interest(share, [*options, *old], MONDAY, gone))
    found = await report(container, share)
    assert (found.calls.value, found.calls.signal) == (0, 0)


async def test_the_ratios_and_their_place(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    await container.options_analytics.record(interest(share, options, MONDAY, MORE_CALLS))
    found = await report(container, share)
    assert found.ratio_interest.value == pytest.approx(1 / 1.2)
    assert found.ratio_volume.value == 1
    assert found.ratio_modified.value is not None
    for ratio in (found.ratio_interest, found.ratio_volume, found.ratio_modified):
        assert ratio.signal is None  # no direction is assumed
        assert "follow" in ratio.reason
        assert ratio.details["percentile"] is None  # 25 days are too few
    assert (found.ratio_interest.sample_size, found.ratio_volume.sample_size) == (24, 24)
    assert found.ratio_modified.sample_size == 2  # only two earlier days have option quotes


async def test_the_unwinding_trigger(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    less = {(EXPIRIES[0], 105, Right.CALL): 850}
    await container.options_analytics.record(interest(share, options, MONDAY, less))
    found = (await report(container, share)).trigger
    # Monday closed at 102; one day's move at 30% is 1.6, so 105 is too far.
    assert (found.details["reading"], found.signal) == (Trigger.NONE, 0)
    assert found.details["call_strike"] == 105.0
    assert found.details["put_strike"] == 95.0
    assert found.details["expiry"] == "2026-03-20"


async def test_missing_and_old_data(container: Container, share: UUID, clock: SimulatedClock) -> None:
    nothing = await report(container, share)
    for item in nothing.measures:
        assert (item.value, item.signal) == (None, None)
        assert item.reason
    await setup(container, share)
    clock.advance(timedelta(days=5))
    old = await report(container, share, clock.now())
    for item in old.measures:
        assert (item.value, item.signal) == (None, None)
        assert "old" in item.reason


async def test_the_routes(container: Container, share: UUID) -> None:
    options = await setup(container, share)
    app = create_app(container)
    item = interest(share, options, MONDAY, MORE_CALLS)
    body = {
        "underlying_id": str(share), "day": str(MONDAY), "available_at": item.available_at.isoformat(),
        "source": SOURCE,
        "contracts": [
            {"option_id": str(c.option_id), "open_interest": c.open_interest, "volume": None}
            for c in item.contracts[:4]
        ],
    }  # fmt: skip
    async with browser(app) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        reply = await client.post("/api/v1/analytics/options/open-interest", json=body)
        assert reply.status_code == 200, reply.text
        assert reply.json() == {"day": str(MONDAY), "contracts": 4, "usable_from": "2026-03-03T13:00:00Z"}
        found = await client.get(f"/api/v1/analytics/options/{share}?source={SOURCE}")
        assert found.status_code == 200, found.text
        data = found.json()
        assert data["research_only"] is True
        names = ("calls", "puts", "ratio_interest", "ratio_volume", "ratio_modified", "trigger", "combined")
        for name in names:
            assert {"as_of", "available_at", "data_day", "source", "delayed"} < set(data[name]), name
        assert data["calls"]["data_day"] == str(MONDAY)
        assert data["calls"]["signal"] is None  # most contracts are missing
        same_day = body | {"available_at": at(MONDAY, 20).isoformat()}
        assert (
            await client.post("/api/v1/analytics/options/open-interest", json=same_day)
        ).status_code == 422


async def test_the_history_of_the_ratios_leaves_missing_days_empty(container: Container, share: UUID) -> None:
    await setup(container, share)  # nothing was reported for Monday yet
    found = await container.options_analytics.history(share, days=10, as_of=NOW)
    days = dict(found)
    assert days[MONDAY] is None
    friday = days[FRIDAY]
    assert friday is not None
    assert friday.ratio_interest == pytest.approx(1)
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Vera", Role.VIEWER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        rows = (await client.get(f"/api/v1/analytics/options/{share}/history?days=10")).json()
    by_day = {row["day"]: row for row in rows}
    assert by_day[str(MONDAY)] == {
        "day": str(MONDAY), "ratio_interest": None, "ratio_volume": None, "ratio_modified": None,
        "source": None, "available_at": None,
    }  # fmt: skip
    assert by_day[str(FRIDAY)]["ratio_interest"] == pytest.approx(1)
