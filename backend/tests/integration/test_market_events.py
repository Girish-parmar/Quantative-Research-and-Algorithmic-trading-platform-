from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.market_events.errors import EventError
from quantdesk.market_events.models import EventKind, HaltNotice, NewEvent

ANNOUNCED = datetime(2024, 12, 2, 21, 5, tzinfo=UTC)
HAPPENS = datetime(2024, 12, 19, 21, 30, tzinfo=UTC)
SECOND = timedelta(seconds=1)
ANNA = uuid4()
FROM, TO = datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 12, 31, tzinfo=UTC)


def earnings(instrument_id: UUID) -> NewEvent:
    source, title = "company website", "Results"
    return NewEvent(EventKind.EARNINGS, instrument_id, HAPPENS, None, ANNOUNCED, source, title)


async def test_an_event_is_never_visible_before_it_was_announced(container: Container) -> None:
    share, events = await add_share(container), container.market_events
    added = await events.record(earnings(share), by=ANNA)
    assert await events.between(share, FROM, TO, as_of=ANNOUNCED - SECOND) == []
    assert await events.between(share, FROM, TO, as_of=ANNOUNCED) == [added]
    assert (await events.next_earnings(share, as_of=ANNOUNCED - SECOND)).status == "unknown"
    assert (await events.next_earnings(share, as_of=ANNOUNCED)).at == HAPPENS


async def test_a_change_keeps_what_was_known_before(container: Container) -> None:
    share, events = await add_share(container), container.market_events
    first = await events.record(earnings(share), by=ANNA)
    moved, told = HAPPENS + timedelta(days=5), ANNOUNCED + timedelta(days=3)
    await events.revise(first.key, by=ANNA, source="press release", available_at=told, starts_at=moved)
    cancelled = told + timedelta(days=1)
    await events.revise(first.key, by=ANNA, source="press release", available_at=cancelled, cancelled=True)
    answers = [await events.next_earnings(share, as_of=when) for when in (told - SECOND, told, cancelled)]
    assert [answer.at for answer in answers] == [HAPPENS, moved, None]
    with pytest.raises(EventError):
        await events.revise(first.key, by=ANNA, source="late", available_at=told, starts_at=HAPPENS)


async def test_an_unknown_earnings_date_is_unknown_and_a_fund_has_none(container: Container) -> None:
    share, fund = await add_share(container), await add_share(container, "SPY", kind="etf")
    now = container.clock.now()
    assert (await container.market_events.next_earnings(share, as_of=now)).status == "unknown"
    assert (await container.market_events.next_earnings(fund, as_of=now)).status == "none"
    await container.market_events.record(earnings(share), by=ANNA)
    after = await container.market_events.next_earnings(share, as_of=HAPPENS + SECOND)
    assert after.status == "unknown"  # the old date says nothing about the next one


async def test_a_halt_holds_until_trading_resumes(container: Container, clock: SimulatedClock) -> None:
    share, events, now = await add_share(container, "AAA"), container.market_events, clock.now()
    halt = HaltNotice("AAA", "T1", now - timedelta(minutes=2), None)
    assert await events.sync_halts([halt, replace(halt, symbol="NOT-OURS")]) == 1
    assert await events.sync_halts([halt]) == 0
    assert await events.restrictions(share, as_of=now - SECOND) == []  # we did not know yet
    (active,) = await events.restrictions(share, as_of=now)
    assert active.kind is EventKind.HALT
    clock.advance(timedelta(minutes=5))
    resumes = clock.now() + timedelta(minutes=10)
    assert await events.sync_halts([replace(halt, resumes_at=resumes)]) == 1
    assert len(await events.restrictions(share, as_of=resumes - SECOND)) == 1
    assert await events.restrictions(share, as_of=resumes) == []


async def test_a_market_wide_halt_reaches_every_instrument(container: Container) -> None:
    share, now = await add_share(container), container.clock.now()
    whole = NewEvent(EventKind.HALT, None, now, None, now, "exchange notice", "Circuit breaker")
    await container.market_events.record(whole, by=ANNA)
    assert [e.kind for e in await container.market_events.restrictions(share, as_of=now)] == [EventKind.HALT]


async def test_an_impossible_event_is_refused(container: Container) -> None:
    share, now = await add_share(container), container.clock.now()
    for bad in (
        {"available_at": now + SECOND},
        {"source": " "},
        {"ends_at": HAPPENS - SECOND},
        {"instrument_id": None},
        {"starts_at": HAPPENS.replace(tzinfo=None)},
    ):
        with pytest.raises(EventError):
            await container.market_events.record(replace(earnings(share), **bad), by=ANNA)


async def test_the_app_cannot_change_an_event(container: Container) -> None:
    for command in ("update market_events set title = 'x'", "delete from market_events"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(command))


async def test_events_through_the_web(container: Container) -> None:
    share = await add_share(container)
    async with browser(create_app(container)) as client:
        owner = (await container.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, owner))
        body = {
            "kind": "earnings",
            "instrument_id": str(share),
            "starts_at": HAPPENS.isoformat(),
            "available_at": ANNOUNCED.isoformat(),
            "source": "company website",
            "title": "Results",
        }
        added = await client.post("/api/v1/events", json=body)
        assert added.status_code == 200, added.text
        query = {"instrument_id": str(share), "start": FROM.isoformat(), "end": TO.isoformat()}
        found = (await client.get("/api/v1/events", params=query)).json()
        assert [event["title"] for event in found["events"]] == ["Results"]
        assert found["earnings"]["status"] == "unknown"  # the next one after today
        before = query | {"as_of": (ANNOUNCED - SECOND).isoformat()}
        assert (await client.get("/api/v1/events", params=before)).json()["events"] == []
        tomorrow = query | {"as_of": (container.clock.now() + timedelta(days=1)).isoformat()}
        assert (await client.get("/api/v1/events", params=tomorrow)).status_code == 422
        period = {"start": "2026-12-24", "end": "2026-12-28"}
        days = (await client.get("/api/v1/events/calendar", params=period)).json()
        assert [(day["day"], day["closes"]) for day in days] == [
            ("2026-12-24", "2026-12-24T18:00:00Z"),
            ("2026-12-28", "2026-12-28T21:00:00Z"),
        ]


async def test_earnings_over_time_give_the_same_answers_one_by_one(container: Container) -> None:
    share, fund = await add_share(container), await add_share(container, "FUND", "etf")
    now = container.clock.now()
    events, days = container.market_events, [now - timedelta(days=number) for number in range(90, -1, -1)]
    first = await events.record(
        NewEvent(EventKind.EARNINGS, share, now - timedelta(days=30), None, days[10], "sample", "Q1"),
        by=uuid4(),
    )
    await events.revise(
        first.key, by=uuid4(), available_at=days[30], source="sample", starts_at=now - timedelta(days=20)
    )
    await events.record(
        NewEvent(EventKind.EARNINGS, share, now + timedelta(days=3), None, days[40], "sample", "Q2"),
        by=uuid4(),
    )
    last = await events.record(
        NewEvent(EventKind.EARNINGS, share, now - timedelta(days=25), None, days[50], "sample", "wrong"),
        by=uuid4(),
    )
    await events.revise(last.key, by=uuid4(), available_at=days[60], source="sample", cancelled=True)
    for item in (share, fund):
        together = await events.earnings_over_time(item, days)
        assert together == [await events.next_earnings(item, as_of=day) for day in days]
    assert len({answer.at for answer in await events.earnings_over_time(share, days)}) == 5
    assert await events.earnings_over_time(share, []) == []


async def test_splits_of_many_are_the_same_as_one_by_one(container: Container) -> None:
    shares = [await add_share(container, name) for name in ("AAA", "BBB", "CCC")]
    now = container.clock.now()
    begin, end = now - timedelta(days=30), now
    for share, days in ((shares[0], 5), (shares[0], 9), (shares[1], 40)):
        event = NewEvent(
            EventKind.SPLIT, share, now - timedelta(days=days), None, now - timedelta(days=days + 1), "s", "x"
        )
        await container.market_events.record(event, by=uuid4())
    await container.market_events.record(earnings(shares[2]), by=uuid4())
    for as_of in (now, now - timedelta(days=8)):
        many = await container.market_events.splits_of_many(shares, begin, end, as_of=as_of)
        for share in shares:
            found = await container.market_events.between(share, begin, end, as_of=as_of)
            assert many.get(share, []) == [e.starts_at for e in found if e.kind is EventKind.SPLIT]
    assert set(many) == {shares[0]}
