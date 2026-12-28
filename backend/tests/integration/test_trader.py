"""The engine on the real database: the same orders as in memory, restarts, one process per account."""

import asyncio
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from datetime import timedelta
from decimal import Decimal as D
from itertools import pairwise
from math import sin
from typing import Any
from uuid import UUID, uuid4

import pytest
from engine_samples import Floor, compare, rules
from integration_helpers import add_share, browser, sign_in
from live_samples import SavedMinutes
from order_samples import ACCOUNT, ACME, NOW
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from test_orders import OWNER, Trading, month_of_days
from test_strategies import AnyEvidence, approving

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.trader import Supervisor, Trader, name_of, trade
from quantdesk.apps.wiring import Container, Evidence, build_container
from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Bar, Mode, OrderState, Quote
from quantdesk.core.errors import SystemProblem
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.providers.replay import Replay
from quantdesk.livedata.service import LiveDataService
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.orders.models import SavedOrder
from quantdesk.portfolio.models import Details
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Deployment, Stage

MINUTE = timedelta(minutes=1)
CLOSE = {"price": "close"}
AVERAGE = {"indicator": "sma", "period": 5}
MOVING = rules(
    entry=compare(CLOSE, ">", AVERAGE),
    exit=compare(CLOSE, "<", 98),
    stop_loss_pct=0.012,
    adjustments=[
        {
            "id": "half", "mode": "once", "when": compare({"measure": "position_loss_pct"}, ">=", 0.002),
            "action": {"type": "reduce", "fraction": 0.5},
        }
    ],
)  # fmt: skip


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


def waves(instrument_id: UUID, count: int = 60) -> list[Bar]:
    """Up and down by 3%, with a bad moment now and then."""
    closes = [round(100 + 3 * sin(i / 4) - 1.5 * (i % 17 == 9), 2) for i in range(count + 1)]
    bars = []
    for number, (first, last) in enumerate(pairwise(closes)):
        start = NOW + number * MINUTE
        a, b = D(str(first)), D(str(last))
        prices = a, max(a, b) + D("0.10"), min(a, b) - D("0.10"), b
        bars.append(Bar(instrument_id, start, start + MINUTE, start + MINUTE, *prices, D(1000)))
    return bars


async def moments(bars: list[Bar]) -> list[tuple[Any, list[Trade]]]:
    """What the replay plays, one entry for each time."""
    clock = SimulatedClock(NOW)
    found: list[tuple[Any, list[Trade]]] = []
    stream = Replay(SavedMinutes(*bars), clock, bars[0].start, bars[-1].end).stream([bars[0].instrument_id])
    async with aclosing(stream) as events:
        async for event in events:
            if isinstance(event, Trade):
                found[-1][1].append(event)
            elif not found or found[-1][0] != clock.now():
                found.append((clock.now(), []))
    return found


def shape(order: SavedOrder) -> tuple[Any, ...]:
    """Everything that matters. IDs differ, because each run has its own."""
    legs = [(leg.side, leg.quantity, leg.opens_position) for leg in order.intent.legs]
    return (
        order.intent.created_at, order.intent.purpose, legs, order.intent.limit_price, order.state,
        order.done, order.reason,
    )  # fmt: skip


async def in_memory(document: dict[str, Any]) -> list[tuple[Any, ...]]:
    """As a backtest does it."""
    floor = Floor()
    await floor.price(ACME, "100")
    await floor.ready()
    floor.deploy(document)
    bars = waves(ACME.id)
    for at, trades in await moments(bars):
        floor.clock.move_to(at)
        floor.strategies.bars.bars[ACME.id] = [bar for bar in bars if bar.end <= at]
        for one in trades:
            await floor.price(ACME, str(one.price), 1000)
        await floor.engine.cycle(ACCOUNT)
        await floor.hear()
    return [shape(order) for order in await floor.all()]


class Desk(Trading):
    """The container, with one strategy on one paper account."""

    deployment: Deployment

    async def put(self, document: dict[str, Any]) -> Deployment:
        service = approving(self.container)
        version = (await service.save(document, by=OWNER)).version
        for state in (State.TESTED, State.VALIDATED, State.PAPER):
            await service.move(version.id, state, by=OWNER, reason="test", evidence_id=uuid4())
        self.deployment = await service.deploy(
            version.id, self.account, D(100_000), {}, by=OWNER, key=str(uuid4())
        )
        return self.deployment

    async def all(self) -> list[SavedOrder]:
        return await self.orders.of_strategy(self.account, self.deployment.version_id)


@pytest.fixture
async def desk(container: Container) -> AsyncIterator[Desk]:
    account = (await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(120_000), Details(NOW, "start", "t"))
    await container.brokers.connect(account, BrokerName.SIMULATED, {"cash": "120000"}, by=OWNER)
    item = await add_share(container)
    await container.livedata.watch(item)
    await month_of_days(container, item)
    yield Desk(container, account, item)


class Played:
    """The replay as a price source. Between two moments the trader has its turn."""

    name = "replay"

    def __init__(self, clock: SimulatedClock, bars: list[Bar], after: Callable[[int], Any]) -> None:
        self.clock, self.bars, self.after = clock, bars, after

    async def stream(self, _: object) -> AsyncGenerator[PriceEvent]:
        for number, (at, trades) in enumerate(await moments(self.bars)):
            self.clock.move_to(at)
            yield Beat()
            for one in trades:
                yield one
                cent, many = D("0.01"), D(1000)
                yield Quote(one.instrument_id, one.price - cent, one.price + cent, many, many, at, at)
            await self.after(number)


def live_prices(desk: Desk, bars: list[Bar]) -> LiveDataService:
    box = desk.container
    saved, calendar = SavedMinutes(*bars), UsCalendar()
    return LiveDataService(box.database, box.clock, calendar, box.max_price_age, saved, grace=timedelta(0))


async def replayed(desk: Desk, settings: Settings, clock: SimulatedClock, restart_every: int) -> None:
    bars = waves(desk.item)
    live = live_prices(desk, bars)
    current = desk.container
    trader = Trader(current, desk.account)

    async def after(number: int) -> None:
        nonlocal current, trader
        await live.save_prices()
        await trader.turn()
        await Desk(current, desk.account, desk.item).hear()
        if restart_every and number % restart_every == 1:
            old, current = current, build_container(settings, clock)
            trader = Trader(current, desk.account)
            if old is not desk.container:
                await old.close()

    await live.run_once(Played(clock, bars, after))
    if current is not desk.container:
        await current.close()


@pytest.mark.parametrize("restart_every", [0, 4])
async def test_the_same_data_gives_the_same_orders(
    desk: Desk, settings: Settings, clock: SimulatedClock, restart_every: int
) -> None:
    """In memory as in a backtest, and as a replay through the database. Also if the trader often stops."""
    await desk.put(MOVING)
    await replayed(desk, settings, clock, restart_every)
    found = [shape(order) for order in await desk.all()]
    assert found == await in_memory(MOVING)
    kinds = [order[1] for order in found if order[4] is OrderState.FILLED]
    assert {"entry", "exit", "adjustment"} <= set(kinds)
    assert len(found) > 6
    assert (await desk.orders.reconcile(desk.account)).is_clean


async def test_a_container_that_ends_while_sending_makes_no_second_order(
    desk: Desk, settings: Settings, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The broker has the order, the database only knows that it was going to be sent."""
    await desk.put(rules(entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1)))
    submit = SimulatedBroker.submit

    async def lost(self: SimulatedBroker, *given: Any) -> None:
        await submit(self, *given)
        raise SystemExit

    bars = waves(desk.item, 3)
    live = live_prices(desk, bars)

    async def after(number: int) -> None:
        await live.save_prices()
        if number != 5:
            return
        with monkeypatch.context() as patch:
            patch.setattr(SimulatedBroker, "submit", lost)
            with pytest.raises(SystemExit):
                await Trader(desk.container, desk.account).turn()

    await live.run_once(Played(clock, bars[:2], after))
    (order,) = await desk.all()
    assert order.state is not OrderState.FILLED
    again = build_container(settings, clock)
    try:
        for _ in range(3):
            clock.advance(timedelta(seconds=5))
            await desk.price("100")
            await Trader(again, desk.account).turn()
        (order,) = await desk.all()
        assert order.state is OrderState.FILLED
        broker = await again.brokers.of(desk.account)
        assert [item.quantity for item in await broker.positions(desk.account)] == [order.done[0]]
    finally:
        await again.close()


# ---- the connection ----


async def test_a_new_process_compares_the_records_before_it_does_anything(desk: Desk) -> None:
    """Also if the process before it did that a moment ago."""
    await desk.price("100")
    for expected in (1, 2):
        trader = Trader(desk.container, desk.account)
        for _ in range(2):
            await trader.turn()
        async with desk.container.database.transaction() as session:
            assert await session.scalar(text("select count(*) from reconciliations")) == expected


async def test_after_a_lost_connection_the_records_are_compared_first(desk: Desk) -> None:
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        await asyncio.sleep(0)

    trader = Trader(desk.container, desk.account, sleep)
    listening = asyncio.create_task(trader.listen())
    broker = await desk.container.brokers.of(desk.account)
    assert isinstance(broker, SimulatedBroker)
    try:
        await _until(lambda: desk.orders.blocked(desk.account), ())
        await desk.price("100")
        order = await desk.orders.place(desk.wish(5))
        await desk.price("100")
        await _until(lambda: _state(desk, order.id), OrderState.FILLED)  # by the message of the broker
        broker.faults.down = True
        await _until(lambda: _is_blocked(desk), True)
        while len(waited) < 9:
            await asyncio.sleep(0.01)
        assert waited[:9] == [1, 2, 4, 8, 16, 32, 60, 60, 60]
        broker.faults.down = False
        await _until(lambda: desk.orders.blocked(desk.account), ())
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)


async def _state(desk: Desk, order_id: str) -> OrderState:
    return (await desk.orders.get(order_id)).state


async def _is_blocked(desk: Desk) -> bool:
    return bool(await desk.orders.blocked(desk.account))


async def _until(look: Callable[[], Any], wanted: object) -> None:
    async with asyncio.timeout(10):
        while await look() != wanted:
            await asyncio.sleep(0.02)


# ---- one process for each account ----


async def test_an_account_is_traded_only_once(desk: Desk, settings: Settings, clock: SimulatedClock) -> None:
    async with desk.container.database.only_one(name_of(desk.account)):
        with pytest.raises(SystemProblem, match="running already"):
            await asyncio.wait_for(trade(build_container(settings, clock), desk.account), 10)
        async with desk.container.database.only_one(name_of(uuid4())):
            pass
    async with desk.container.database.only_one(name_of(desk.account)):
        pass


async def test_a_trader_that_lost_its_lock_ends(
    desk: Desk, settings: Settings, clock: SimulatedClock
) -> None:
    working = asyncio.create_task(trade(build_container(settings, clock), desk.account))
    try:
        await _until(lambda: _beats(desk), True)
        async with desk.container.database.transaction() as session:
            await session.execute(
                text("select pg_terminate_backend(pid) from pg_locks where locktype = 'advisory'")
            )
        with pytest.raises(OperationalError):
            await asyncio.wait_for(working, 10)
    finally:
        working.cancel()
        await asyncio.gather(working, return_exceptions=True)


async def _beats(desk: Desk) -> bool:
    return await desk.container.operations.last_beat(name_of(desk.account)) is not None


async def test_the_supervisor_starts_restarts_and_stops(
    desk: Desk, clock: SimulatedClock, caplog: pytest.LogCaptureFixture
) -> None:
    boss = Supervisor(desk.container, (sys.executable, "-c", "import time; time.sleep(60)"))
    try:
        await boss.look()
        first = boss.running[desk.account]
        await boss.look()
        assert boss.running == {desk.account: first}
        first.kill()
        await first.wait()
        await boss.look()
        second = boss.running[desk.account]
        assert (second.pid != first.pid, "ended. It was started again" in caplog.text) == (True, True)
        clock.advance(timedelta(seconds=31))
        await boss.look()
        third = boss.running[desk.account]
        assert (second.returncode is not None, "did not answer" in caplog.text) == (True, True)
        await desk.container.brokers.lock(desk.account)
        await boss.look()
        assert (boss.running, third.returncode is not None) == ({}, True)
    finally:
        await boss.close()


# ---- deployments ----


async def test_deployments_through_the_api(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Evidence, "covers", AnyEvidence.covers)
    trader = (await desk.container.access.invite("Tess", Role.TRADER)).user_id
    first = await desk.put(rules())
    async with browser(create_app(desk.container)) as client:
        client.cookies.set("__Host-session", await sign_in(desk.container, trader))
        base = "/api/v1/strategies/deployments"
        body = {"version_id": str(first.version_id), "account_id": str(desk.account), "capital": "5000"}
        assert (await client.post(base, json=body)).status_code == 422
        head = {"Idempotency-Key": "a-first-try"}
        assert (await client.post(base, json=body, headers=head)).status_code == 409  # it runs already
        for stage in ("paused", "closing"):
            reply = await client.post(f"{base}/{first.id}/stage", json={"stage": stage, "reason": "enough"})
            assert (reply.status_code, reply.json()["stage"]) == (200, stage)
        back = await client.post(f"{base}/{first.id}/stage", json={"stage": "running", "reason": "again"})
        assert back.status_code == 409
        await Trader(desk.container, desk.account).turn()
        (seen,) = (await client.get(base, params={"account_id": str(desk.account)})).json()
        assert (seen["stage"], seen["capital"]) == ("stopped", "100000")
        made = await client.post(base, json=body, headers=head)
        assert (made.status_code, made.json()["stage"]) == (200, "running")
        assert (await client.post(base, json=body, headers=head)).json() == made.json()
        other = await client.post(base, json=body | {"capital": "6000"}, headers=head)
        assert (other.status_code, "used" in other.json()["message"]) == (422, True)
        none = await client.post(f"{base}/{uuid4()}/stage", json={"stage": "paused", "reason": "x"})
        assert none.status_code == 404
    found = await desk.container.strategies.deployments(desk.account, active=True)
    assert [item.stage for item in found] == [Stage.RUNNING]


async def test_the_program_cannot_change_what_was_deployed(desk: Desk) -> None:
    await desk.put(rules())
    for change in ("update deployments set capital = 1", "delete from deployments"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with desk.container.database.transaction() as session:
                await session.execute(text(change))


async def test_an_order_fills_although_its_size_moves_the_price(container: Container) -> None:
    """The simulated broker adds the effect of the size to the price. The limit has to leave room for it."""
    account = (await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(120_000), Details(NOW, "start", "t"))
    await container.brokers.connect(account, BrokerName.SIMULATED, {"cash": "120000"}, by=OWNER)
    item = await add_share(container)
    await container.livedata.watch(item)
    await month_of_days(container, item, swing="3")
    desk = Desk(container, account, item)
    await desk.price("100")
    (found,) = (await container.engine._parts.market.facts([item], NOW)).values()
    assert D("0.002") < found.room <= D("0.01")
    await desk.put(rules(entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1)))
    price, minutes = D(100), [NOW + n * MINUTE for n in range(3)]
    bars = [Bar(item, at, at + MINUTE, at + MINUTE, price, price, price, price, D(1000)) for at in minutes]
    live = live_prices(desk, bars)

    async def after(_: int) -> None:
        await live.save_prices()
        await Trader(container, account).turn()
        await desk.hear()

    await live.run_once(Played(container.clock, bars, after))  # type: ignore[arg-type]
    first = (await desk.all())[0]
    (fill, *_) = await container.orders.fills(first.id)
    assert first.state is OrderState.FILLED
    assert first.seen is not None and first.intent.limit_price is not None
    assert first.seen.ask < fill.price <= first.intent.limit_price
