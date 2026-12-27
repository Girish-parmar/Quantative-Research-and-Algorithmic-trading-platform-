"""Models through the queue, the database, the real features and the routes."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import day_bars
from engine_samples import compare, rules
from integration_helpers import add_share, browser, sign_in
from ledger_samples import FUTURE
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from validation_samples import momentum

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import backtest_worker, research_jobs
from quantdesk.apps.wiring import Container
from quantdesk.backtest.models import Setup
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Mode, Timeframe
from quantdesk.features.models import FeatureKind, FeatureSpec
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.labels import LabelSpec
from quantdesk.ml.model_store import ModelState, SavedModel, unpack
from quantdesk.ml.models import Method, ModelRun, RunState, Wish
from quantdesk.ml.repository import GONE, MOST_TRIES, SavedRuns
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Moment, Run, StepKind
from quantdesk.strategies.service import StrategyService

OWNER, DAYS = uuid4(), 650
SINCE = 275
"""So many trading days after the learning are over when the clock begins."""
FEATURES = (
    FeatureSpec("one_day", FeatureKind.RETURN),
    FeatureSpec("average", FeatureKind.INDICATOR, indicator="rsi", parameters={"period": 5}),
    FeatureSpec("spread", FeatureKind.HISTORICAL_VOLATILITY, bars=10),
)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(day_bars([100.0] * DAYS)[-1].end + timedelta(days=400))


async def shares(container: Container, strength: float, *names: str, count: int = DAYS) -> tuple[UUID, ...]:
    found = []
    for seed, name in enumerate(names):
        share = await add_share(container, name)
        bars = day_bars(momentum(count, seed, strength), share)
        rows = tuple(RawBar(b.start, b.end, b.open, b.high, b.low, b.close, b.volume) for b in bars)
        series = Series(share, Timeframe.D1, "sample", Adjustment.SPLIT)
        batch = Incoming(series, bars[0].start, bars[-1].end, rows, ((b"x", "csv"),))
        await container.history.save(batch, by=OWNER, accept_reason="made up")
        found.append(share)
    return tuple(found)


@pytest.fixture
async def items(container: Container) -> AsyncIterator[tuple[UUID, ...]]:
    yield await shares(container, 0.45, "ACME", "BETA")


def wish(items: tuple[UUID, ...], **changes: Any) -> Wish:
    line = day_bars([100.0] * DAYS)
    base: dict[str, Any] = {
        "instrument_ids": items, "start": line[0].start.date(), "end": line[-1].start.date(),
        "features": FEATURES, "label": LabelSpec(bars=1), "methods": (Method.LOGISTIC,), "source": "sample",
    }  # fmt: skip
    return Wish(**(base | changes))


async def ask(container: Container, asked: Wish) -> ModelRun:
    return await container.models.ask(asked, by=OWNER, key=str(uuid4()))


async def work(container: Container) -> None:
    (job,) = (job for job in research_jobs(container) if job.name == "models")
    assert await job.run()


async def test_a_run_from_the_wish_to_the_report(container: Container, items: tuple[UUID, ...]) -> None:
    item = await ask(container, wish(items))
    assert item.state is RunState.WAITING
    await work(container)
    done = await container.models.get(item.id)
    assert done.report is not None, done.problem
    assert done.report.best is Method.LOGISTIC
    assert done.report.names == ("one_day", "average", "spread")
    assert all(len(value) == 64 for value in done.report.data.values())
    assert [found.id for found in await container.models.newest()] == [item.id]
    again = await ask(container, wish(items, methods=(Method.LOGISTIC, Method.FOREST), seed=2))
    await work(container)
    report = (await container.models.get(again.id)).report
    assert report is not None
    assert report.attempts == 3  # another seed is another attempt
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with container.database.transaction() as session:
            await session.execute(text("delete from model_runs"))


async def test_agents_with_the_real_fees(
    container: Container, items: tuple[UUID, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("quantdesk.ml.rl_agents._STEPS", 1200)  # enough to see that all parts fit together
    item = await ask(container, wish(items, methods=(Method.PPO,), parts=2))
    await work(container)
    done = await container.models.get(item.id)
    assert done.report is not None, done.problem
    assert [line.name for line in done.report.trading] == ["nothing", "holding", "random", "ppo"]
    assert done.report.trading[1].trades == 4
    assert done.report.trading[1].costs > 4 * 0.00025 * 0.98 / 2  # the spread alone would be this
    await container.instruments.add(replace(FUTURE, valid_from=container.clock.now()), {})
    with pytest.raises(ModelInputError, match="only trade shares"):
        await container.model_parts.fees.of(FUTURE.id)


async def test_a_feature_that_knows_too_much_stops_the_run(container: Container) -> None:
    item = await ask(container, wish(await shares(container, 0.75, "TOLD")))
    await work(container)
    failed = await container.models.get(item.id)
    assert failed.state is RunState.FAILED
    assert "one_day uses the future" in failed.problem


async def test_a_worker_that_is_gone_loses_its_run(
    container: Container, items: tuple[UUID, ...], clock: SimulatedClock
) -> None:
    store = SavedRuns(container.database)
    item = await ask(container, wish(items))
    for number in range(MOST_TRIES):
        found = await store.claim(clock.now(), f"code {number}")
        assert found is not None
        assert (found.id, found.code_version) == (item.id, f"code {number}")
        assert await store.claim(clock.now(), "2") is None
        clock.advance(GONE + timedelta(seconds=1))
    assert await store.claim(clock.now(), "2") is None
    failed = await container.models.get(item.id)
    assert failed.state is RunState.FAILED
    assert "without a result" in failed.problem
    await store.finish(item.id, clock.now(), None, "too late")
    assert (await container.models.get(item.id)).problem == failed.problem


async def test_the_routes(container: Container, items: tuple[UUID, ...]) -> None:
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        client.headers["Idempotency-Key"] = "my-model-1"
        asked, base = wish(items), "/api/v1/models/runs"
        body = {
            "instrument_ids": [str(item) for item in items], "start": str(asked.start),
            "end": str(asked.end), "source": "sample", "methods": ["logistic"], "label": {"bars": 1},
            "features": [{"name": "one_day", "kind": "return"}],
        }  # fmt: skip
        answer = await client.post(base, json=body)
        assert answer.status_code == 202, answer.text
        run = answer.json()
        assert (await client.post(base, json=body)).json() == run
        assert (await client.get(f"{base}/{run['id']}")).json() == {"run": run, "report": None}
        await work(container)
        found = (await client.get(f"{base}/{run['id']}")).json()
        assert [line["method"] for line in found["report"]["lines"]] == ["dummy", "logistic"]
        assert found["report"]["attempts"] == 1
        assert [item["id"] for item in (await client.get(base)).json()] == [run["id"]]
        assert (await client.post(f"{base}/{run['id']}/stop")).status_code == 409
        assert (await client.get(f"{base}/{uuid4()}")).status_code == 404
        client.headers["Idempotency-Key"] = "my-model-2"
        late = await client.post(base, json=body | {"end": str(container.clock.now().date())})
        assert (late.status_code, late.json()["code"]) == (409, "HOLDOUT_USED")
        wrongs: list[dict[str, Any]] = [
            {"methods": []},
            {"prices": "raw"},
            {"features": []},
            {"label": {"bars": 0}},
        ]
        for wrong in wrongs:
            assert (await client.post(base, json=body | wrong)).status_code == 422


# ---- a model as a signal ----


@pytest.fixture
async def model(container: Container) -> SavedModel:
    """It learned on 650 days, and there are prices until today."""
    found = await shares(container, 0.45, "ACME", "BETA", count=DAYS + SINCE)
    await ask(container, wish(found))
    await work(container)
    (saved,) = await container.models.models()
    return saved


class AnyEvidence:
    async def shows(self, version_id: UUID, state: State, evidence_id: UUID) -> bool:
        return True

    async def covers(self, version_id: UUID, values: Mapping[str, object]) -> bool:
        return True


def approving(container: Container) -> StrategyService:
    """The same service, with test results that say yes."""
    service = container.strategies
    return StrategyService(
        container.database, container.clock, service.compiler, service.runner, container.indicators,
        AnyEvidence(),
    )  # fmt: skip


def follow(model: SavedModel, **changes: Any) -> dict[str, Any]:
    """Hold the share as long as the model finds a rise likely."""
    chance = {"measure": "model", "model": str(model.id)}
    base: dict[str, Any] = {
        "timeframe": "1d", "entry": compare(chance, ">", 0.55), "exit": compare(chance, "<", 0.5),
        "sizing": {"method": "share_of_equity", "share": 0.02},
        "data": {"source": "sample", "prices": "split"},
    }  # fmt: skip
    return rules(**(base | changes))


async def on_paper(container: Container, document: dict[str, Any]) -> Run:
    service = approving(container)
    version = (await service.save(document, by=OWNER)).version
    for state in (State.TESTED, State.VALIDATED, State.PAPER):
        await service.move(version.id, state, by=OWNER, reason="test", evidence_id=uuid4())
    return Run(version.id, uuid4(), Mode.PAPER)


async def test_a_model_is_a_signal_and_sends_no_order(container: Container, model: SavedModel) -> None:
    """J18 of the test plan. The answer opens a step of the strategy. An order needs risk after that."""
    assert (model.number, model.method, model.state) == (1, Method.LOGISTIC, ModelState.ACTIVE)
    now = container.clock.now()
    sure = {"measure": "model", "model": str(model.id)}
    run = await on_paper(
        container, follow(model, entry=compare(sure, ">", 0.0), exit=compare(sure, "<", 0.0))
    )
    service = approving(container)
    actions, notes = await service.step(run, Moment(now))
    assert {action.step.kind for action in actions} == {StepKind.ENTRY}, notes
    async with container.database.transaction() as session:
        for table in ("orders", "risk_decisions"):
            assert await session.scalar(text(f"select count(*) from {table}")) == 0  # noqa: S608
    # a person takes the model away, and the same rules open nothing
    await container.models.retire(model.id, "I do not trust it")
    again = await on_paper(
        container, follow(model, name="Again", entry=compare(sure, ">", 0.0), exit=compare(sure, "<", 0.0))
    )
    actions, notes = await service.step(again, Moment(now))
    assert not actions
    assert "I do not trust it" in str(notes)


async def test_a_backtest_uses_what_the_model_knew_on_each_day(
    container: Container, model: SavedModel
) -> None:
    version = (await container.strategies.save(follow(model), by=OWNER)).version.id
    about = await container.validations.parts.subjects.about(version, {})
    assert about.models_until == model.wish.end
    setup = Setup(version, {}, model.wish.start + timedelta(days=60), model.wish.end, D(100_000))
    asked = await container.backtests.ask(setup, by=OWNER, key=str(uuid4()))
    worker = backtest_worker(container)
    assert await worker.run_next()
    done = await container.backtests.get(asked.id)
    assert done.result is not None, done.problem
    assert done.result.trades.trades > 5
    report = (await container.models.get(model.run_id)).report
    assert report is not None
    first = report.periods[0].learned_until.date()
    moved = [day.day for day in done.result.days if day.equity != setup.cash]
    assert min(moved) > first  # before that the model knew nothing, so nothing was bought


async def test_a_saved_model_cannot_be_changed(container: Container, model: SavedModel) -> None:
    store = SavedRuns(container.database)
    assert await store.model(uuid4()) is None
    pieces = unpack(await store.numbers(model.id), model.sha256)
    assert len(pieces) == 5
    assert pieces[-1].known_from == model.learned_until
    for change in ("update models set numbers = 'x'", "update models set sha256 = 'x'", "delete from models"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(change))
    assert await store.leave(model.id, ModelState.RETIRED, "old", container.clock.now())
    assert not await store.leave(model.id, ModelState.DRIFTED, "late", container.clock.now())
    with pytest.raises(ModelInputError, match="not used any more"):
        await container.models.retire(model.id, "again")


async def test_a_stopped_run_saves_no_model(container: Container, items: tuple[UUID, ...]) -> None:
    store, now = SavedRuns(container.database), container.clock.now()
    await ask(container, wish(items))
    (item,) = [await store.claim(now, "1")]
    assert item is not None
    await store.stop(item.id, now)
    model = SavedModel(uuid4(), item.id, 0, Method.LOGISTIC, item.wish, now, 0.5, (), {}, "x", "1", now)
    await store.finish(item.id, now, None, "", (model, b"x"))
    assert await store.models() == []


async def test_the_owner_is_told_about_a_drift(
    container: Container, model: SavedModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = uuid4()

    async def owners() -> list[UUID]:
        return [user]

    container.notifications.recipients = owners
    (job,) = (job for job in research_jobs(container) if job.name == "model check")
    await job.run()
    assert (await container.models.model(model.id)).state is ModelState.ACTIVE
    monkeypatch.setattr("quantdesk.ml.model_store.Shape.change", lambda shape, values: 100.0)
    await job.run()  # not twice on one day
    assert await container.notifications.inbox(user) == []
    container.clock.advance(timedelta(days=1, minutes=1))  # type: ignore[attr-defined]
    await job.run()
    assert (await container.models.model(model.id)).state is ModelState.DRIFTED
    (alert,) = await container.notifications.inbox(user)
    assert alert.code == "MODEL_DRIFT"
    assert "Model 1 is not used any more" in alert.title


async def test_the_routes_of_saved_models(container: Container, model: SavedModel) -> None:
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        (found,) = (await client.get("/api/v1/models")).json()
        assert (found["number"], found["state"], found["method"]) == (1, "active", "logistic")
        place = f"/api/v1/models/{model.id}"
        assert (await client.get(place)).json() == found
        assert (await client.get(f"/api/v1/models/{uuid4()}")).status_code == 404
        assert (await client.post(f"{place}/retire", json={"reason": ""})).status_code == 422
        gone = (await client.post(f"{place}/retire", json={"reason": "old"})).json()
        assert (gone["state"], gone["reason"]) == ("retired", "old")
        assert (await client.post(f"{place}/retire", json={"reason": "old"})).status_code == 409
