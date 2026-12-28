"""The made-up market: everything works without an account at a broker."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID

import pytest
from engine_samples import compare, rules
from integration_helpers import browser, sign_in
from test_orders import OWNER
from test_trader import Desk

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.marketdata import live_prices
from quantdesk.apps.research import backtest_worker
from quantdesk.apps.scheduler import scheduler_jobs
from quantdesk.apps.trader import Trader
from quantdesk.apps.wiring import SAMPLE, Container, SampleOptions, Samples, build_container
from quantdesk.backtest.models import Setup
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.database import Database
from quantdesk.core.domain import Mode, OrderState, Timeframe
from quantdesk.history.models import Adjustment, Incoming, Series
from quantdesk.history.providers.synthetic import SAMPLES
from quantdesk.instruments.models import Instrument, Source
from quantdesk.livedata.models import PriceStatus
from quantdesk.livedata.providers.replay import SamplePrices
from quantdesk.portfolio.models import Details
from quantdesk.strategies.lifecycle import State
from quantdesk.validation.service import ValidationWorker

SECOND = timedelta(seconds=1)


@pytest.fixture
async def market(
    settings: Settings, database: Database, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Container]:
    """It is 9:30 in New York, on a trading day."""
    monkeypatch.setattr(Samples, "_USUAL", timedelta(days=20))
    monkeypatch.setattr(Samples, "_DAYS", {Timeframe.M1: timedelta(days=5), Timeframe.D1: timedelta(days=60)})
    own = settings.live_prices.model_copy(update={"source": SAMPLE})
    built = build_container(settings.model_copy(update={"live_prices": own}), clock)
    yield built
    await built.close()


async def find(market: Container, symbol: str = "DEMO1") -> Instrument:
    return await market.instruments.from_symbol(Source.OWN, symbol, market.clock.now())


async def play(
    market: Container, clock: SimulatedClock, seconds: int, turn: Callable[[], Awaitable[None]] | None = None
) -> None:
    end = clock.now() + timedelta(seconds=seconds)

    class Over(Exception):
        pass

    async def sleep(wait: float) -> None:
        clock.move_to(clock.now() + timedelta(seconds=wait))
        if clock.now() > end:
            raise Over
        if turn is not None:
            await turn()

    with pytest.raises(Over):
        await market.livedata.run_once(SamplePrices(market.samples, clock, sleep=sleep))


async def test_the_prices_of_every_day_are_added_once(market: Container, clock: SimulatedClock) -> None:
    await market.samples.update()
    item, now = await find(market), clock.now()
    batches = await market.history.batches(item.id)
    assert {batch.series.timeframe for batch in batches} == set(Timeframe)
    assert all(batch.accepted and not batch.findings for batch in batches)
    await market.samples.update()
    assert len(await market.history.batches(item.id)) == len(batches)

    clock.move_to(now + timedelta(days=1))
    await market.samples.update()
    series = Series(item.id, Timeframe.D1, SAMPLE, Adjustment.SPLIT)
    days = await market.history.bars(series, now - timedelta(days=9), clock.now(), as_of=clock.now())
    assert days.bars[-1].start.date() == date(2025, 1, 2)
    assert days.missing == 0
    assert {price.instrument_id for price in await market.livedata.prices()} == {
        (await find(market, symbol)).id for symbol in SAMPLES
    }


async def test_all_symbols_and_their_days_come_first(
    market: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The minutes take most of the time. Until then nobody may read that DEMO5 is not known."""
    order, save = list[tuple[UUID, Timeframe]](), market.history.save

    async def watched(incoming: Incoming, **more: Any) -> Any:
        if not order:
            assert [(await find(market, symbol)).symbol for symbol in SAMPLES] == list(SAMPLES)
        order.append((incoming.series.instrument_id, incoming.series.timeframe))
        return await save(incoming, **more)

    monkeypatch.setattr(market.history, "save", watched)
    await market.samples.update()
    ids = [(await find(market, symbol)).id for symbol in SAMPLES]
    assert order[: len(ids)] == [(one, Timeframe.D1) for one in ids]


async def test_it_also_starts_after_a_day_that_closed_early(market: Container, clock: SimulatedClock) -> None:
    """Counted back from 13:00, a period would begin in the middle of a trading day."""
    clock.move_to(datetime(2025, 12, 25, 12, 0, tzinfo=UTC))
    await market.samples.update()
    batches = await market.history.batches((await find(market)).id)
    assert {batch.series.timeframe for batch in batches if batch.accepted} == set(Timeframe)


EXAMPLE = {
    "schema_version": 1, "name": "Example", "universe": ["DEMO5"], "timeframe": "1d",
    "data": {"source": SAMPLE, "prices": "split"},
    "parameters": {"days": {"type": "int", "default": 4, "min": 3, "max": 8, "step": 1}},
    "sets": [{
        "id": "main", "legs": [{"kind": "share", "side": "buy"}],
        "sizing": {"method": "share_of_equity", "share": 0.02},
        "entry": compare({"price": "close"}, ">", {"indicator": "sma", "period": "$days"}),
        "exit": compare({"price": "close"}, "<", {"indicator": "sma", "period": "$days"}),
    }],
}  # fmt: skip
"""The screen "New strategy" offers the same one."""


@pytest.mark.parametrize("today", [date(2026, 12, 28)])
async def test_the_example_passes_the_real_checks_and_starts_on_paper(
    market: Container, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch, today: date
) -> None:
    """No pass mark is changed for it. Without the pattern in DEMO5 nobody could ever try paper trading."""
    monkeypatch.setattr(Samples, "_DAYS", {Timeframe.D1: None, Timeframe.M1: timedelta(days=5)})
    clock.move_to(datetime(today.year, today.month, today.day, 13, tzinfo=UTC))
    await market.samples.update()
    strategies, checks = market.strategies, market.validations
    version = (await strategies.save(EXAMPLE, by=OWNER)).version.id
    random_one = (await strategies.save(EXAMPLE | {"universe": ["DEMO1"]}, by=OWNER)).version.id
    kept = today - timedelta(days=366)
    setup = Setup(version, {}, kept - timedelta(days=730), kept, D(100_000))
    tester = backtest_worker(market)
    worker = ValidationWorker(checks, tester)

    luck = await checks.ask(replace(setup, version_id=random_one), by=OWNER, key="luck")
    assert await worker.run_next()
    found = (await checks.get(luck.id)).result
    assert found is not None and not found.passed  # the same rules where nothing was planted

    test = await market.backtests.ask(setup, by=OWNER, key="test")
    assert await tester.run_next()
    await strategies.move(version, State.TESTED, by=OWNER, reason="test", evidence_id=test.id)
    check = await checks.ask(setup, by=OWNER, key="check")
    assert await worker.run_next()
    final = await checks.ask_final(check.id, by=OWNER, key="final")
    assert await worker.run_next()
    for item in (check, final):
        result = (await checks.get(item.id)).result
        assert result is not None
        assert [(gate.name, gate.value) for gate in result.gates if not gate.passed] == []
    await strategies.move(version, State.VALIDATED, by=OWNER, reason="test", evidence_id=final.id)
    await strategies.move(version, State.PAPER, by=OWNER, reason="test")

    account = (await market.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await market.portfolio.deposit(account, D(100_000), Details(clock.now(), "start", "t"))
    await market.brokers.connect(account, BrokerName.SIMULATED, {"cash": "100000"}, by=OWNER)
    await strategies.deploy(version, account, D(100_000), {}, by=OWNER, key="run")
    trader = Trader(market, account)

    async def turn() -> None:
        await market.livedata.save_prices()
        await trader.turn()

    done = []
    for session in market.calendar.sessions(clock.now(), clock.now() + timedelta(days=12)):
        clock.move_to(session.opens)
        await market.samples.update()
        await play(market, clock, 75, turn)
        orders = await market.orders.of_strategy(account, version)
        done = [order for order in orders if order.state is OrderState.FILLED]
        if done:
            break
    assert done, "It bought nothing in the first days."
    assert [held.symbol for held in (await market.portfolio.value(account)).held] == ["DEMO5"]


async def test_made_up_options_fill_the_option_readings(
    market: Container, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing else brings option prices into the application yet, so these screens would stay empty."""
    monkeypatch.setattr(SampleOptions, "_BACK", timedelta(days=45))
    await market.sample_options.update()  # before there are any symbols
    await market.samples.update()
    await market.sample_options.update()
    item, now = await find(market), clock.now()
    levels = await market.volatility.history(item.id, days=44, as_of=now)
    assert len(levels) > 25
    values = [level.value for _, level in levels if level is not None]
    assert len(values) == len(levels)
    assert [value for value in values if value is None or not 0.1 < value < 0.5] == []
    known = [value for value in values if value is not None]
    assert max(known) - min(known) > 0.03  # it moves, not only by rounding

    interest = await market.options_analytics.history(item.id, days=44, as_of=now)
    assert all(totals is not None for _, totals in interest[:-1])
    price = await market.volatility.report(item.id, SAMPLE, Adjustment.SPLIT, as_of=now)
    assert price.implied.value is not None
    report = await market.options_analytics.report(item.id, SAMPLE, Adjustment.SPLIT, as_of=now)
    ratios = (report.ratio_interest, report.ratio_volume, report.ratio_modified)
    for measure in (report.calls, report.puts, *ratios):
        assert measure.value is not None, (measure.name, measure.reason)

    recorded = list[Any]()
    monkeypatch.setattr(market.volatility, "record", recorded.append)
    monkeypatch.setattr(market.options_analytics, "record", recorded.append)
    await market.sample_options.update()
    assert recorded == []  # a second run adds nothing


async def test_only_the_made_up_source_makes_prices(market: Container, container: Container) -> None:
    names = {"made-up prices", "made-up options"}
    assert names <= {job.name for job in scheduler_jobs(market)}
    assert not names & {job.name for job in scheduler_jobs(container)}


async def test_what_the_owner_no_longer_follows_stays_so(market: Container, clock: SimulatedClock) -> None:
    await market.samples.update()
    item = await find(market)
    await market.livedata.unwatch(item.id)
    clock.move_to(clock.now() + timedelta(days=1))
    await market.samples.update()
    assert item.id not in {price.instrument_id for price in await market.livedata.prices()}


async def test_live_prices_are_fresh_and_agree_with_the_past(
    market: Container, clock: SimulatedClock
) -> None:
    await market.samples.update()
    item, start = await find(market), clock.now()
    await play(market, clock, 125)
    price = await market.livedata.price_for_entry(item.id)
    assert price.bid is not None and price.ask is not None and price.bid < price.ask
    built = await market.livedata.bars(item.id, Timeframe.M1, start, clock.now(), as_of=clock.now())
    past = await market.samples.minutes(item.id, start, start + timedelta(minutes=2))
    assert [(b.start, b.open, b.high, b.low, b.close, b.volume) for b in built] == [
        (b.start, b.open, b.high, b.low, b.close, b.volume) for b in past or []
    ]
    clock.move_to(datetime(2025, 1, 4, 15, 0, tzinfo=UTC))  # a Saturday
    assert {p.status for p in await market.livedata.prices()} == {PriceStatus.CLOSED}


async def test_a_lost_connection_is_filled_from_the_same_prices(
    market: Container, clock: SimulatedClock
) -> None:
    await market.samples.update()
    item, start = await find(market), clock.now()
    await play(market, clock, 70)
    clock.move_to(start + timedelta(minutes=10))
    await play(market, clock, 95)
    built = await market.livedata.bars(item.id, Timeframe.M1, start, clock.now(), as_of=clock.now())
    past = await market.samples.minutes(item.id, start, start + timedelta(minutes=11))
    assert [(b.start, b.close) for b in built] == [(b.start, b.close) for b in past or []]


async def test_it_needs_no_login_and_shows_nothing_for_a_real_symbol(
    market: Container, clock: SimulatedClock
) -> None:
    used = []

    async def run(source: SamplePrices) -> None:
        async with aclosing(source.stream([])) as events:
            used.append((source.name, await anext(events)))

    market.livedata.run = run  # type: ignore[method-assign,assignment]
    await live_prices(market)
    assert [name for name, _ in used] == [SAMPLE]


async def test_shares_can_be_added_by_hand(market: Container) -> None:
    async with browser(create_app(market)) as client:
        owner = (await market.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(market, owner))
        assert (await client.get("/api/v1/auth/session")).json()["prices"] == SAMPLE
        body = {"symbol": "SPY", "kind": "etf", "exchange": "ARCA", "since": "2016-01-01"}
        reply = await client.post("/api/v1/instruments", json=body)
        assert reply.status_code == 200, reply.text
        found = await market.instruments.from_symbol(Source.ALPACA, "SPY", market.clock.now())
        assert (str(found.id), found.tick_size) == (reply.json()["id"], D("0.01"))
        assert await market.samples.minutes(found.id, market.clock.now(), market.clock.now() + SECOND) == []
        for change in (
            {},
            {"symbol": "spy"},
            {"symbol": "DEMO1"},
            {"kind": "option"},
            {"since": "2100-01-01"},
        ):
            symbol = {"symbol": "QQQ"} if change else {}
            assert (await client.post("/api/v1/instruments", json=body | symbol | change)).status_code == 422


async def test_a_strategy_trades_on_paper_without_any_account(
    market: Container, clock: SimulatedClock
) -> None:
    """From the made-up price to the filled order: all of it is the real application."""
    await market.samples.update()
    account = (await market.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await market.portfolio.deposit(account, D(100_000), Details(clock.now(), "start", "t"))
    await market.brokers.connect(account, BrokerName.SIMULATED, {"cash": "100000"}, by=OWNER)
    desk = Desk(market, account, (await find(market)).id)
    close = {"price": "close"}
    plan = rules(entry=compare(close, ">", 1), exit=compare(close, "<", 1))
    await desk.put(plan | {"universe": ["DEMO1"], "data": {"source": SAMPLE, "prices": "split"}})
    trader = Trader(market, account)

    async def turn() -> None:
        await market.livedata.save_prices()
        await trader.turn()
        await desk.hear()

    await play(market, clock, 90, turn)
    filled = [order for order in await desk.all() if order.state is OrderState.FILLED]
    assert len(filled) == 1
    price = await market.livedata.price_for_entry(desk.item)
    broker = await market.brokers.of(account)
    (held,) = await broker.positions(account)
    assert (held.symbol, held.quantity) == ("DEMO1", filled[0].done[0])
    assert price.ask is not None and held.average_price is not None
    assert abs(D(held.average_price) - price.ask) < price.ask / 50
    assert (await market.orders.reconcile(account)).is_clean
