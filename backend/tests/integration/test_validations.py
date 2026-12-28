"""Checks and final tests through the queue, the database and the routes."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import day_bars, noise
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from validation_samples import momentum, trend

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import backtest_worker, research_jobs
from quantdesk.apps.wiring import Container
from quantdesk.backtest.errors import BacktestError
from quantdesk.backtest.models import Asked, Result, Setup, State, in_new_york
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Mode, Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.lifecycle import State as Life
from quantdesk.validation.errors import HoldoutError
from quantdesk.validation.models import FinalPeriod, Trial, TrialState, Validation
from quantdesk.validation.repository import SavedFinals, SavedTrials
from quantdesk.validation.service import ValidationWorker

OWNER = uuid4()
DAYS = 800


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(day_bars([100.0] * DAYS)[-1].end + timedelta(days=1))


async def save(container: Container, bars: Sequence[Bar]) -> None:
    rows = tuple(RawBar(b.start, b.end, b.open, b.high, b.low, b.close, b.volume) for b in bars)
    series = Series(bars[0].instrument_id, Timeframe.D1, "sample", Adjustment.RAW)
    batch = Incoming(series, bars[0].start, bars[-1].end, rows, ((b"x", "csv"),))
    await container.history.save(batch, by=OWNER, accept_reason="made up")


class Lab:
    def __init__(self, container: Container, bars: Sequence[Bar], version: UUID) -> None:
        self.container, self.bars, self.version = container, bars, version
        self.service = container.validations
        self.tester = backtest_worker(container)
        self.worker = ValidationWorker(self.service, self.tester)

    def setup(self, **changes: Any) -> Setup:
        kept = in_new_york(self.container.clock.now()) - timedelta(days=365)
        base: dict[str, Any] = {
            "version_id": self.version, "values": {}, "start": self.bars[60].start.date(),
            "end": kept - timedelta(days=1), "cash": D(100_000),
        }  # fmt: skip
        return Setup(**(base | changes))

    async def check(self, **changes: Any) -> Validation:
        return await self.service.ask(self.setup(**changes), by=OWNER, key=str(uuid4()))

    async def done(self, item: Validation) -> Validation:
        assert await self.worker.run_next()
        return await self.service.get(item.id)


async def lab_with(container: Container, closes: Sequence[float]) -> Lab:
    item = await add_share(container)
    bars = day_bars(closes, item)
    await save(container, bars)
    version = (await container.strategies.save(trend(), by=OWNER)).version.id
    return Lab(container, bars, version)


@pytest.fixture
async def lab(container: Container) -> AsyncIterator[Lab]:
    """Prices with a planted edge."""
    yield await lab_with(container, momentum(DAYS, 11))


async def test_from_the_first_check_to_paper(lab: Lab) -> None:
    strategies, version = lab.container.strategies, lab.version

    async def move(state: Life, evidence: UUID | None = None) -> None:
        await strategies.move(version, state, by=OWNER, reason="test", evidence_id=evidence)

    check = await lab.done(await lab.check())
    assert check.result is not None, check.problem
    assert [gate.name for gate in check.result.gates if not gate.passed] == []
    trials = await lab.service.trials(version)
    assert check.result.trials == len(trials) == 3
    assert {trial.state for trial in trials} == {TrialState.DONE}
    assert {trial.values for trial in trials} == {'{"days": 4}', '{"days": 5}', '{"days": 6}'}
    assert {trial.source_id for trial in trials} == {check.id}
    assert all(len((trial.data or {})["ACME"]) == 64 and trial.returns for trial in trials)
    # the same test as a backtest is evidence for the first state, and no new attempt
    backtests = lab.container.backtests
    test = await backtests.ask(lab.setup(), by=OWNER, key=str(uuid4()))
    assert await lab.tester.run_next()
    assert await backtests.attempts(version) == 3
    await move(Life.TESTED, test.id)
    with pytest.raises(StrategyError, match="No saved test"):
        await move(Life.VALIDATED, check.id)
    final = await lab.done(await lab.service.ask_final(check.id, by=OWNER, key=str(uuid4())))
    assert final.result is not None, final.problem
    assert final.result.passed, final.result.gates
    assert final.setup.setup.start == check.setup.setup.end + timedelta(days=1)
    with pytest.raises(HoldoutError):
        await lab.service.ask_final(check.id, by=OWNER, key=str(uuid4()))
    await move(Life.VALIDATED, final.id)
    await move(Life.PAPER)
    account = (await lab.container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    with pytest.raises(StrategyError, match="did not pass the final test"):
        await strategies.deploy(version, account, D(1000), {"days": 6}, by=OWNER, key="other-values")
    made = await strategies.deploy(version, account, D(1000), {"days": 5}, by=OWNER, key="these-values")
    assert made.version_id == version


async def test_a_failed_attempt_is_kept(container: Container) -> None:
    lab = await lab_with(container, noise(DAYS, 3))
    early = lab.bars[0].start.date() - timedelta(days=300)
    item = await lab.container.backtests.ask(
        lab.setup(start=early, end=early + timedelta(days=30)), by=OWNER, key="no-prices"
    )
    await lab.tester.run_next()
    assert (await lab.container.backtests.get(item.id)).state is State.FAILED
    (trial,) = await lab.service.trials(lab.version)
    assert (trial.state, trial.sharpe) == (TrialState.FAILED, None)
    assert trial.problem
    found = await lab.done(await lab.check())
    assert found.result is not None
    assert not found.result.passed
    assert found.result.trials == 4


async def test_all_research_stays_away_from_the_kept_days(lab: Lab) -> None:
    kept = lab.setup().end + timedelta(days=1)
    for ask in (lab.service.ask, lab.container.backtests.ask):
        with pytest.raises(HoldoutError, match=str(kept)):
            await ask(lab.setup(end=kept), by=OWNER, key="too-far")
    with pytest.raises(HoldoutError):
        await lab.tester.test(lab.setup(end=kept), lambda _: asyncio.sleep(0))


async def test_nothing_can_be_taken_back(lab: Lab) -> None:
    await lab.check()
    book = lab.service.parts.trials
    first = await book.begin(lab.setup(), uuid4())
    assert await book.begin(lab.setup(cost_multiple=D(2)), uuid4()) == first
    for wrong in (
        "delete from trials",
        "update trials set strategy_id = gen_random_uuid()",
        "update trials set fingerprint = 'x'",
        "delete from holdout_locks",
        "update holdout_locks set first_day = '2020-01-01'",
        "delete from validations",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with lab.container.database.transaction() as session:
                await session.execute(text(wrong))


async def test_a_finished_attempt_never_changes(lab: Lab) -> None:
    store = SavedTrials(lab.container.database)
    first = await lab.service.parts.trials.begin(lab.setup(), uuid4())
    item = await store.get(first)
    assert isinstance(item, Trial)
    day = lab.bars[70].start.date()
    done = replace(
        item, state=TrialState.DONE, trades=4, total_return=0.1, sharpe=0.2, returns={day: 0.1},
        data={"ACME": "abc"},
    )  # fmt: skip
    await store.end(replace(item, state=TrialState.FAILED, problem="no prices"))
    await store.end(done)
    await store.end(replace(item, state=TrialState.FAILED, problem="broken"))
    assert await store.get(first) == done
    assert await store.get(uuid4()) is None
    assert await store.count(item.strategy_id) == 1


async def test_only_one_gets_the_final_test(lab: Lab) -> None:
    """Two at the same time, and later a copy with the same rules."""
    store, now = SavedFinals(lab.container.database), lab.container.clock.now()
    two = [await lab.check() for _ in range(2)]
    strategy = await lab.service.parts.subjects.strategy_of(lab.version)
    symbols = [lab.bars[0].instrument_id]
    got = await asyncio.gather(*(store.use(strategy, each.id, "rules", symbols, now) for each in two))
    assert sorted(got) == [False, True]
    winner = two[got.index(True)]
    assert await store.use(strategy, winner.id, "rules", symbols, now)  # the same one may go on
    copy = (await lab.container.strategies.save(trend(name="A copy"), by=OWNER)).version.id
    other = await lab.service.parts.subjects.strategy_of(copy)
    assert await store.get(other) is None
    with pytest.raises(RuntimeError):
        await store.use(other, two[0].id, "rules", symbols, now)
    period = await lab.service.parts.finals.period(copy)
    assert not await store.use(other, two[0].id, "rules", symbols, now)
    assert await store.used_for(symbols, period) == 1
    assert await store.used_for([uuid4()], period) == 0
    after = period.last_day + timedelta(days=1)
    later = FinalPeriod(other, after, after + timedelta(days=9), now)
    assert await store.used_for(symbols, later) == 0
    before = period.first_day - timedelta(days=1)
    assert await store.used_for(symbols, FinalPeriod(other, before, before, now)) == 0
    assert await store.use(other, two[0].id, "other rules", symbols, now)


async def test_a_check_can_be_stopped(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    item = await lab.check()

    async def stops(self: Any, setup: Setup, tell: Any, **_: Any) -> None:
        await lab.service.stop(item.id)
        await tell(0.5)

    monkeypatch.setattr(type(lab.tester), "test", stops)
    found = await lab.done(item)
    assert (found.state, found.result) == (State.STOPPED, None)
    (trial,) = await lab.service.trials(lab.version)  # it counts all the same
    assert trial.state is TrialState.BEGUN


async def test_the_routes(lab: Lab) -> None:
    async with browser(create_app(lab.container)) as client:
        user = (await lab.container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(lab.container, user))
        client.headers["Idempotency-Key"] = "my-check-1"
        setup, base = lab.setup(), "/api/v1/validations"
        body = {"version_id": str(lab.version), "start": str(setup.start), "end": str(setup.end)}
        assert (await client.get(f"{base}/final-period/{lab.version}")).json() is None
        answer = await client.post(base, json=body)
        assert answer.status_code == 202, answer.text
        found = answer.json()
        assert (found["state"], found["purpose"]) == ("waiting", "check")
        address = f"{base}/{found['id']}"
        assert (await client.post(f"{address}/final")).status_code == 409
        assert (await client.get(address)).json()["verdict"] is None
        await lab.worker.run_next()
        verdict = (await client.get(address)).json()["verdict"]
        assert (verdict["passed"], verdict["trials"], len(verdict["gates"])) == (True, 3, 8)
        assert D(verdict["costs"]["fees"]) > 0
        assert [line["multiple"] for line in verdict["other_costs"]] == ["0", "1", "2", "3"]
        assert verdict["trades"]["trades"] >= 30
        trials = (await client.get(f"{base}/trials/{lab.version}")).json()
        assert len(trials) == 3
        assert [item["id"] for item in (await client.get(base)).json()] == [found["id"]]
        period = (await client.get(f"{base}/final-period/{lab.version}")).json()
        assert not period["is_used"]
        client.headers["Idempotency-Key"] = "my-final-1"
        final = await client.post(f"{address}/final")
        assert (final.status_code, final.json()["purpose"]) == (202, "final")
        assert (await client.post(f"{base}/{final.json()['id']}/stop")).json()["state"] == "stopped"
        client.headers["Idempotency-Key"] = "my-test-1"
        test = await client.post("/api/v1/backtests", json=body)
        assert test.json()["trials"] == 3
        assert [item["trials"] for item in (await client.get("/api/v1/backtests")).json()] == [3]
        refused = await client.post("/api/v1/backtests", json=body | {"end": period["first_day"]})
        assert refused.status_code == 409
        assert refused.json()["code"] == "HOLDOUT_USED"
        assert (await client.post(base, json=body | {"cost_multiple": 2})).status_code == 422


async def test_the_research_process_makes_checks(container: Container) -> None:
    assert {"beat", "backtests", "validations"} <= {job.name for job in research_jobs(container)}


async def test_a_backtest_of_the_kept_days_is_refused_in_the_worker_too(lab: Lab) -> None:
    """The wish was made when it was allowed, for example by an older version of the app."""
    setup = lab.setup(end=lab.setup().end + timedelta(days=5))
    parts = lab.container.backtests.parts
    now = parts.clock.now()
    item: Asked[Setup, Result] = Asked(
        uuid4(), setup, State.WAITING, 0.0, "", "1", "x", OWNER, now, None, None
    )
    await parts.store.add(item, "old-wish")
    await lab.tester.run_next()
    found = await lab.container.backtests.get(item.id)
    assert found.result is None
    assert "kept for the final test" in found.problem
    with pytest.raises(BacktestError):
        await lab.container.backtests.stop(item.id)
