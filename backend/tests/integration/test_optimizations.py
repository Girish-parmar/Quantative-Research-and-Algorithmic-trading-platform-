"""Searches through the queue, the database and the routes."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import CLOSE, noise
from engine_samples import compare
from integration_helpers import browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from test_validations import DAYS, Lab, lab_with
from test_validations import clock as clock
from validation_samples import trend

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.research import research_jobs
from quantdesk.apps.wiring import Container
from quantdesk.backtest.models import Kind, State
from quantdesk.optimize.models import Optimization, Wish
from quantdesk.optimize.search import Method
from quantdesk.optimize.service import OptimizeWorker
from quantdesk.validation.errors import HoldoutError
from quantdesk.validation.models import TrialState

OWNER = uuid4()


def two_parameters() -> dict[str, Any]:
    """The rules refuse shares of 0 and more than 1, although the range of the parameter has them."""
    line = {"indicator": "sma", "period": "$days"}
    return trend(
        name="Two", entry=compare(CLOSE, ">", line), exit=compare(CLOSE, "<", line),
        sizing={"method": "share_of_equity", "share": "$share"},
        parameters={
            "days": {"type": "int", "default": 5, "min": 4, "max": 6, "step": 1},
            "share": {"type": "decimal", "default": 0.009, "min": 0, "max": 0.009, "step": 0.0045},
        },
    )  # fmt: skip


@pytest.fixture
async def lab(container: Container) -> AsyncIterator[Lab]:
    yield await lab_with(container, noise(DAYS, 3))


async def done(lab: Lab, item: Optimization) -> Optimization:
    assert await OptimizeWorker(lab.container.optimizations, lab.tester).run_next()
    return await lab.container.optimizations.get(item.id)


def wish(lab: Lab, version: UUID, **changes: Any) -> Wish:
    setup = lab.setup(version_id=version, kind=Kind.FAST)
    base: dict[str, Any] = {"setup": setup, "method": Method.GRID, "names": ("days",), "count": 18}
    return Wish(**(base | changes))


async def test_every_attempt_is_saved_also_a_refused_one(lab: Lab) -> None:
    version = (await lab.container.strategies.save(two_parameters(), by=OWNER)).version.id
    service = lab.container.optimizations
    item = await service.ask(wish(lab, version, names=("days", "share")), by=OWNER, key="my-search")
    found = await done(lab, item)
    assert found.result is not None, found.problem
    assert len(found.result.attempts) == found.result.trials == 9
    trials = await lab.service.trials(version)
    assert len(trials) == 9
    refused = [trial for trial in trials if trial.state is TrialState.FAILED]
    assert len(refused) == 3
    assert all('"share": "0"' in trial.values and trial.problem for trial in refused)
    assert {trial.source_id for trial in trials} == {item.id}
    again = await service.get(item.id)
    assert again == found
    grid = await service.map(item.id, "days", "share")
    assert grid.down == (D(0), D("0.0045"), D("0.009"))
    assert grid.cells[0] == (None, None, None)
    assert None not in grid.cells[1]
    # the check of the best one knows about all of them
    assert found.result.best is not None
    values = found.result.attempts[found.result.best].values
    check = await lab.done(await lab.check(version_id=version, values=values))
    assert check.result is not None, check.problem
    assert check.result.trials >= 9
    assert not check.result.passed


async def test_no_attempt_reaches_the_kept_days(lab: Lab) -> None:
    kept = lab.setup().end + timedelta(days=1)
    good = wish(lab, lab.version)
    with pytest.raises(HoldoutError, match=str(kept)):
        await lab.container.optimizations.ask(
            replace(good, setup=replace(good.setup, end=kept)), by=OWNER, key="too-far"
        )
    assert list(await lab.service.trials(lab.version)) == []
    item = await lab.container.optimizations.ask(good, by=OWNER, key="near-enough")
    assert (await done(lab, item)).state is State.DONE
    trials = await lab.service.trials(lab.version)
    assert len(trials) == 18
    assert all(trial.end < kept and max(trial.returns or {kept: 0}) < kept for trial in trials)


async def test_a_search_cannot_be_deleted(lab: Lab) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with lab.container.database.transaction() as session:
            await session.execute(text("delete from optimizations"))


async def test_the_routes(lab: Lab) -> None:
    async with browser(create_app(lab.container)) as client:
        user = (await lab.container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(lab.container, user))
        client.headers["Idempotency-Key"] = "my-search-1"
        setup, base = lab.setup(), "/api/v1/optimizations"
        body = {
            "version_id": str(lab.version), "start": str(setup.start), "end": str(setup.end),
            "names": ["days"], "method": "bayes", "count": 12,
        }  # fmt: skip
        answer = await client.post(base, json=body | {"kind": "fast"})
        assert answer.status_code == 202, answer.text
        address = f"{base}/{answer.json()['id']}"
        assert (await client.get(address)).json()["report"] is None
        assert (await client.get(f"{address}/heatmap?across=days&down=days")).status_code == 409
        await done(lab, await lab.container.optimizations.get(UUID(answer.json()["id"])))
        report = (await client.get(address)).json()["report"]
        assert (len(report["attempts"]), report["trials"]) == (12, 12)
        assert {"trades", "costs", "score", "values", "problem"} <= set(report["attempts"][0])
        assert len(report["walk"]["steps"]) == 4
        assert (await client.get(f"{address}/heatmap?across=days&down=days")).status_code == 422
        assert [item["count"] for item in (await client.get(base)).json()] == [12]
        assert (await client.post(f"{address}/stop")).status_code == 409
        wrong: dict[str, Any]
        for wrong in ({"count": 1}, {"count": 501}, {"names": []}, {"method": "x"}, {"names": ["nope"]}):
            client.headers["Idempotency-Key"] = str(uuid4())
            assert (await client.post(base, json=body | wrong)).status_code == 422


async def test_the_research_process_searches(container: Container) -> None:
    assert "optimizations" in {job.name for job in research_jobs(container)}
