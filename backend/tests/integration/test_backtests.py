"""Backtests through the queue, the database, the saved prices and the routes."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import CLOSE, average, day_bars, noise
from engine_samples import compare, rules
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import SavedPrices, backtest_worker, past_maker, research_jobs
from quantdesk.apps.wiring import Container
from quantdesk.backtest.errors import BacktestError
from quantdesk.backtest.models import Backtest, Kind, Result, Setup, State
from quantdesk.backtest.repository import GONE, MOST_TRIES, SavedBacktests
from quantdesk.backtest.service import BacktestWorker
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.history.errors import NoHistoryError
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.history.service import HistoryService
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.lifecycle import State as Life

OWNER = uuid4()


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(day_bars([100.0])[0].end + timedelta(days=700))


def daily(prices: str = "raw", **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timeframe": "1d", "entry": compare(CLOSE, ">", average(5)), "exit": compare(CLOSE, "<", average(5)),
        "stop_loss_pct": None, "sizing": {"method": "share_of_equity", "share": 0.009},
        "data": {"source": "sample", "prices": prices},
    }  # fmt: skip
    return rules(**(base | changes))


async def save(container: Container, bars: Sequence[Bar], adjustment: Adjustment = Adjustment.RAW) -> None:
    rows = tuple(RawBar(b.start, b.end, b.open, b.high, b.low, b.close, b.volume) for b in bars)
    series = Series(bars[0].instrument_id, Timeframe.D1, "sample", adjustment)
    await container.history.save(
        Incoming(series, bars[0].start, bars[-1].end, rows, ((b"x", "csv"),)),
        by=OWNER,
        accept_reason="made up",
    )


class Lab:
    def __init__(self, container: Container, item: UUID, version: UUID) -> None:
        self.container, self.item, self.version = container, item, version
        self.service = container.backtests
        self.worker = backtest_worker(container)

    def setup(self, **changes: Any) -> Setup:
        values: dict[str, Any] = {
            "version_id": self.version, "values": {}, "start": date(2025, 3, 10), "end": date(2025, 6, 2),
            "cash": D(100_000),
        }  # fmt: skip
        return Setup(**(values | changes))

    async def ask(self, key: str = "", **changes: Any) -> Backtest:
        return await self.service.ask(self.setup(**changes), by=OWNER, key=key or str(uuid4()))

    async def done(self, **changes: Any) -> Result:
        item = await self.ask(**changes)
        assert await self.worker.run_next()
        found = await self.service.get(item.id)
        assert found.result is not None, found.problem
        return found.result


@pytest.fixture
async def lab(container: Container) -> AsyncIterator[Lab]:
    item = await add_share(container)
    await save(container, day_bars(noise(120, 4), item))
    version = (await container.strategies.save(daily(), by=OWNER)).version.id
    yield Lab(container, item, version)


async def test_a_wish_is_done_and_its_result_stays(lab: Lab) -> None:
    item = await lab.ask()
    assert (item.state, item.result) == (State.WAITING, None)
    assert await lab.worker.run_next()
    assert not await lab.worker.run_next()
    found = await lab.service.get(item.id)
    assert (found.state, found.progress, found.problem) == (State.DONE, 1.0, "")
    assert found.result is not None
    assert found.result.trades.trades > 3
    assert found.result.fees > 0
    assert len(found.result.data["ACME"]) == 64
    assert found.code_version.startswith("0.")
    assert len(found.limits_hash) == 64
    again = await lab.done()  # the same prices and rules give the same answer
    assert again.days == found.result.days
    assert again.data == found.result.data
    (first, second) = await lab.service.newest(lab.version)
    assert first.asked_at >= second.asked_at
    assert first.result is None  # a list does not carry them


async def test_the_same_key_makes_one_test(lab: Lab) -> None:
    first, second = await lab.ask("same-key-1"), await lab.ask("same-key-1")
    assert first == second
    assert len(await lab.service.newest()) == 1


async def test_two_workers_never_do_the_same_one(lab: Lab) -> None:
    for _ in range(3):
        await lab.ask()
    store, now = SavedBacktests(lab.container.database), lab.container.clock.now()
    found = await asyncio.gather(*(store.claim(now, "x") for _ in range(6)))
    ids = [item.id for item in found if item]
    assert len(ids) == len(set(ids)) == 3


async def test_a_worker_that_is_gone_is_replaced_but_not_forever(lab: Lab, clock: SimulatedClock) -> None:
    item, store = await lab.ask(), SavedBacktests(lab.container.database)
    for _ in range(MOST_TRIES):
        assert await store.claim(clock.now(), "x") is not None
        assert await store.claim(clock.now(), "x") is None  # it is still alive
        clock.advance(GONE + timedelta(seconds=1))
    assert await store.claim(clock.now(), "x") is None
    found = await lab.service.get(item.id)
    assert found.state is State.FAILED
    assert "without a result" in found.problem


async def test_a_test_can_be_stopped(
    lab: Lab, clock: SimulatedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = await lab.ask()
    assert (await lab.service.stop(waiting.id)).state is State.STOPPED
    assert not await lab.worker.run_next()
    running, went_on = await lab.ask(), []

    async def stopped(self: BacktestWorker, setup: Setup, tell: Any) -> None:
        await tell(0.5)
        assert (await lab.service.get(running.id)).progress == 0.5
        await lab.service.stop(running.id)
        await tell(0.6)
        went_on.append(running.id)

    monkeypatch.setattr(BacktestWorker, "test", stopped)
    assert await lab.worker.run_next()
    assert (await lab.service.get(running.id)).state is State.STOPPED
    assert not went_on
    with pytest.raises(BacktestError, match="already ended"):
        await lab.service.stop(running.id)
    with pytest.raises(BacktestError, match="does not exist"):
        await lab.service.stop(uuid4())


async def test_problems_are_told(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(BacktestError, match="must be over"):
        await lab.ask(end=lab.container.clock.now().date())
    with pytest.raises(StrategyError, match="does not exist"):
        await lab.ask(version_id=uuid4())
    early = await lab.ask(start=date(2024, 5, 1), end=date(2024, 6, 1))
    await lab.worker.run_next()
    found = await lab.service.get(early.id)
    assert found.state is State.FAILED
    assert found.problem

    async def broken(*_: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(BacktestWorker, "test", broken)
    item = await lab.ask()
    await lab.worker.run_next()
    found = await lab.service.get(item.id)
    assert found.state is State.FAILED
    assert "secret" not in found.problem


async def test_the_guard_is_asked_again_before_the_test(lab: Lab) -> None:
    class Closed:
        async def check(self, setup: Setup) -> None:
            raise BacktestError("closed now")

    item = await lab.ask()
    lab.service.parts = replace(lab.service.parts, guard=Closed())
    await lab.worker.run_next()
    assert (await lab.service.get(item.id)).problem == "closed now"


async def test_raw_prices_with_a_split_are_refused(lab: Lab) -> None:
    at = day_bars([100.0] * 80)[70].start
    split = NewEvent(EventKind.SPLIT, lab.item, at, None, at - timedelta(days=5), "sample", "split")
    await lab.container.market_events.record(split, by=OWNER)
    item = await lab.ask()
    await lab.worker.run_next()
    assert "split" in (await lab.service.get(item.id)).problem
    adjusted = (await lab.container.strategies.save(daily("split", name="Other"), by=OWNER)).version.id
    await save(lab.container, day_bars(noise(120, 4), lab.item), Adjustment.SPLIT)
    found = await lab.done(version_id=adjusted)
    assert any("adjusted" in note for note in found.notes)


async def test_only_a_real_test_is_evidence(lab: Lab) -> None:
    strategies = lab.container.strategies

    async def move(evidence: UUID | None) -> None:
        await strategies.move(lab.version, Life.TESTED, by=OWNER, reason="test", evidence_id=evidence)

    good, fast, free = await lab.ask(), await lab.ask(kind=Kind.FAST), await lab.ask(cost_multiple=D(0))
    waiting = good.id
    with pytest.raises(StrategyError):
        await move(waiting)
    while await lab.worker.run_next():
        pass
    other = (await strategies.save(daily(name="Other"), by=OWNER)).version.id
    foreign = await lab.ask(version_id=other)
    await lab.worker.run_next()
    for bad in (None, uuid4(), fast.id, free.id, foreign.id):
        with pytest.raises(StrategyError):
            await move(bad)
    await move(good.id)
    with pytest.raises(StrategyError):
        await strategies.move(lab.version, Life.VALIDATED, by=OWNER, reason="test", evidence_id=good.id)


async def test_a_result_cannot_be_deleted(lab: Lab) -> None:
    await lab.done()
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with lab.container.database.transaction() as session:
            await session.execute(text("delete from backtests"))


async def test_the_bars_before_the_first_day_are_loaded(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    ready = await lab.container.strategies.ready(lab.version, {})
    needed = await past_maker(lab.container).bars_needed(ready)
    found = await SavedPrices(lab.container).load(ready, date(2025, 5, 1), date(2025, 5, 30), needed)
    bars = found.past.bars[lab.item]
    assert bars[0].start.date() == date(2025, 1, 2)
    assert bars[-1].start.date() == date(2025, 5, 30)
    minutes = replace(ready, document=ready.document.model_copy(update={"timeframe": Timeframe.M1}))
    asked: list[datetime] = []

    async def bars_from(self: HistoryService, series: Series, start: datetime, *_: Any, **__: Any) -> None:
        asked.append(start)
        raise NoHistoryError("none")

    monkeypatch.setattr(HistoryService, "bars", bars_from)
    with pytest.raises(NoHistoryError):
        await SavedPrices(lab.container).load(minutes, date(2025, 5, 1), date(2025, 5, 30), 400)
    first = lab.container.calendar.sessions(asked[0], bars[-1].end)
    assert (
        sum(session.closes.date() < date(2025, 5, 1) for session in first) >= 22
    )  # for volume and volatility


async def test_days_before_the_first_price_are_not_called_missing(container: Container) -> None:
    item = await add_share(container)
    bars = day_bars(noise(120, 4), item)
    await save(container, bars[:80] + bars[83:])
    version = (await container.strategies.save(daily(), by=OWNER)).version.id
    ready = await container.strategies.ready(version, {})
    found = await SavedPrices(container).load(ready, date(2025, 3, 10), date(2025, 6, 2), 500)
    early, inside = found.notes
    assert early.endswith(
        "the prices begin on 2025-01-02. Older ones would help the indicators at the start."
    )
    assert inside.endswith(": 3 bars are missing.")
    late = await SavedPrices(container).load(ready, date(2025, 5, 20), date(2025, 6, 2), 5)
    assert [note.split(": ")[1] for note in late.notes] == ["3 bars are missing."]


async def test_the_research_process_has_its_jobs(container: Container) -> None:
    assert {"beat", "backtests"} <= {job.name for job in research_jobs(container)}


async def test_the_routes(lab: Lab) -> None:
    async with browser(create_app(lab.container)) as client:
        user = (await lab.container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(lab.container, user))
        client.headers["Idempotency-Key"] = "my-test-1"
        body = {"version_id": str(lab.version), "start": "2025-03-10", "end": "2025-06-02"}
        answer = await client.post("/api/v1/backtests", json=body)
        assert answer.status_code == 202, answer.text
        found = answer.json()
        assert found["state"] == "waiting"
        address = f"/api/v1/backtests/{found['id']}"
        assert (await client.get(address)).json()["result"] is None
        await lab.worker.run_next()
        report = (await client.get(address)).json()["result"]
        assert D(report["costs"]["fees"]) > 0
        assert D(report["costs"]["slippage"]) > 0
        assert report["trades"]["trades"] == len([line for line in report["lines"] if line["closed_at"]])
        assert {"equity", "benchmark", "day"} == set(report["days"][0])
        assert [item["id"] for item in (await client.get("/api/v1/backtests")).json()] == [found["id"]]
        assert (await client.post(f"{address}/stop")).status_code == 409
        for wrong in ({"cash": "NaN"}, {"cost_multiple": -1}, {"kind": "x"}, {"more": 1}):
            client.headers["Idempotency-Key"] = str(uuid4())
            assert (await client.post("/api/v1/backtests", json=body | wrong)).status_code == 422
