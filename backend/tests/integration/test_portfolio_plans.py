"""Plans from saved prices and finished backtests, through the database and the routes."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest
from backtest_samples import day_bars, noise
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from validation_samples import trend

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import backtest_worker
from quantdesk.apps.wiring import Container
from quantdesk.backtest.models import Kind, Setup
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.history.errors import NoHistoryError
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.portfolio_opt.errors import PortfolioPlanError
from quantdesk.portfolio_opt.methods import Method
from quantdesk.portfolio_opt.models import Item, ItemKind, Wish

OWNER, DAYS = uuid4(), 260
NAMES = ("ACME", "BETA", "CORE", "DELT", "ECHO", "FOXT")


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(day_bars([100.0] * DAYS)[-1].end + timedelta(days=500))


async def save(container: Container, item: UUID, seed: int, days: slice = slice(None)) -> None:
    bars = day_bars(noise(DAYS, seed, 0.004 * (seed + 1)), item)[days]
    rows = tuple(RawBar(b.start, b.end, b.open, b.high, b.low, b.close, b.volume) for b in bars)
    series = Series(item, Timeframe.D1, "sample", Adjustment.SPLIT)
    batch = Incoming(series, bars[0].start, bars[-1].end, rows, ((b"x", "csv"),))
    await container.history.save(batch, by=OWNER, accept_reason="made up")


@pytest.fixture
async def items(container: Container) -> AsyncIterator[list[Item]]:
    found = []
    for seed, name in enumerate(NAMES):
        share = await add_share(container, name)
        await save(container, share, seed)
        found.append(Item(ItemKind.INSTRUMENT, share))
    yield found


def wish(items: list[Item], end: date | None = None) -> Wish:
    days = [bar.start.date() for bar in day_bars([100.0] * DAYS)]
    return Wish(tuple(items), days[0], end or days[-1], source="sample")


async def test_a_plan_of_shares(container: Container, items: list[Item]) -> None:
    plan = await container.plans.make(wish(items), by=OWNER, key="my-plan-1")
    assert plan.names == NAMES
    assert (plan.each, plan.total) == (0.10, 0.5)  # 5% for a fall of 10%, from the owner's file
    assert [line.method for line in plan.lines] == list(Method)
    for line in plan.lines:
        assert max(line.weights) <= 0.10 + 1e-9
        assert sum(line.weights) == pytest.approx(0.5)
        assert line.cash == pytest.approx(0.5)
        assert line.past.days == 129
    careful = plan.lines[1]
    assert careful.weights[0] > careful.weights[-1]  # the last one moves six times as much
    assert all(len(plan.data[name]) == 64 for name in NAMES)
    assert any("Dividends" in note for note in plan.notes)
    assert await container.plans.get(plan.id) == plan
    assert await container.plans.make(wish(items), by=OWNER, key="my-plan-1") == plan
    assert await container.plans.newest() == [plan]
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with container.database.transaction() as session:
            await session.execute(text("delete from portfolio_plans"))


async def test_only_days_that_all_have(container: Container, items: list[Item]) -> None:
    share = await add_share(container, "LATE")
    await save(container, share, 7, slice(60, None))
    plan = await container.plans.make(
        wish([*items, Item(ItemKind.INSTRUMENT, share)]), by=OWNER, key="my-plan-1"
    )
    assert any("60 days are left out" in note for note in plan.notes)
    assert plan.lines[0].past.days == 199 - 199 // 2 - 1
    empty = await add_share(container, "NONE")
    with pytest.raises(NoHistoryError):
        await container.plans.make(
            wish([*items, Item(ItemKind.INSTRUMENT, empty)]), by=OWNER, key="my-plan-2"
        )


async def test_a_strategy_can_be_an_item(container: Container, items: list[Item]) -> None:
    data = trend(data={"source": "sample", "prices": "split"})
    version = (await container.strategies.save(data, by=OWNER)).version.id
    asked = wish(items)
    setup = Setup(version, {}, asked.start + timedelta(days=70), asked.end, D(100_000))
    made = [
        await container.backtests.ask(each, by=OWNER, key=str(uuid4()))
        for each in (setup, replace(setup, kind=Kind.FAST))
    ]
    waiting = Item(ItemKind.BACKTEST, made[0].id)
    with pytest.raises(PortfolioPlanError, match="not finished"):
        await container.plans.make(wish([*items, waiting]), by=OWNER, key="too-early")
    worker = backtest_worker(container)
    while await worker.run_next():
        pass
    plan = await container.plans.make(wish([*items, waiting]), by=OWNER, key="my-plan-1")
    assert plan.names[-1] == "Simple, version 1"
    assert plan.lines[1].weights[-1] == pytest.approx(0.10)  # it holds less than 1% of its money in shares
    assert len(plan.data[plan.names[-1]]) == 64
    with pytest.raises(PortfolioPlanError, match="whole trading loop"):
        await container.plans.make(
            wish([*items, Item(ItemKind.BACKTEST, made[1].id)]), by=OWNER, key="a-fast-one"
        )


async def test_the_routes(container: Container, items: list[Item]) -> None:
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        client.headers["Idempotency-Key"] = "my-plan-1"
        asked, base = wish(items), "/api/v1/portfolio-plans"
        things = [{"kind": item.kind, "id": str(item.id)} for item in items]
        body = {
            "items": things, "start": str(asked.start),
            "end": str(asked.end), "methods": ["hrp"], "source": "sample", "total": 0.3,
        }  # fmt: skip
        answer = await client.post(base, json=body)
        assert answer.status_code == 200, answer.text
        plan = answer.json()
        assert [line["method"] for line in plan["lines"]] == ["equal", "hrp"]
        assert sum(plan["lines"][1]["weights"].values()) == pytest.approx(0.3)
        assert plan["lines"][1]["costs"] > 0
        assert (await client.get(f"{base}/{plan['id']}")).json() == plan
        assert (await client.get(base)).json() == [plan]
        assert (await client.get(f"{base}/{uuid4()}")).status_code == 404
        client.headers["Idempotency-Key"] = "my-plan-2"
        for wrong in ({"items": things[:1]}, {"total": 0.6}, {"methods": ["best"]}, {"prices": "raw"}):
            assert (await client.post(base, json=body | wrong)).status_code == 422
