"""Models through the queue, the database, the real features and the routes."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import day_bars
from integration_helpers import add_share, browser, sign_in
from ledger_samples import FUTURE
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from validation_samples import momentum

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import research_jobs
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.features.models import FeatureKind, FeatureSpec
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.labels import LabelSpec
from quantdesk.ml.models import Method, ModelRun, RunState, Wish
from quantdesk.ml.repository import GONE, MOST_TRIES, SavedRuns

OWNER, DAYS = uuid4(), 650
FEATURES = (
    FeatureSpec("one_day", FeatureKind.RETURN),
    FeatureSpec("average", FeatureKind.INDICATOR, indicator="rsi", parameters={"period": 5}),
    FeatureSpec("spread", FeatureKind.HISTORICAL_VOLATILITY, bars=10),
)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(day_bars([100.0] * DAYS)[-1].end + timedelta(days=400))


async def shares(container: Container, strength: float, *names: str) -> tuple[UUID, ...]:
    found = []
    for seed, name in enumerate(names):
        share = await add_share(container, name)
        bars = day_bars(momentum(DAYS, seed, strength), share)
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
