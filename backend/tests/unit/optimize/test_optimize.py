"""Every attempt is counted, no search sees the final test, and luck does not become an edge."""

from dataclasses import replace
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import CLOSE, noise
from engine_samples import compare
from validation_samples import OWNER, Desk, desk_with, momentum, trend

from quantdesk.apps.wiring import StrategySubjects
from quantdesk.backtest.models import State, in_new_york
from quantdesk.core.errors import ErrorCode
from quantdesk.optimize.errors import OptimizeError
from quantdesk.optimize.models import Optimization, Report, Wish
from quantdesk.optimize.search import Method
from quantdesk.optimize.service import (
    FEWEST_TRADES,
    OptimizeParts,
    OptimizeService,
    OptimizeWorker,
    walk,
)
from quantdesk.validation.errors import HoldoutError
from quantdesk.validation.models import TrialState

KEY = "a-key-of-a-person"


class Lab:
    """The desk of the checks, with a queue for searches."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        parts, strategies = desk.service.parts, desk.strategies
        subjects = StrategySubjects(strategies, desk.models)  # type: ignore[arg-type]
        queue: Any = type(desk.queue)()
        self.service = OptimizeService(
            OptimizeParts(queue, subjects, subjects, desk.trials, parts.finals, desk.clock, "1", "limits")
        )
        self.worker = OptimizeWorker(self.service, desk.tester)

    def wish(self, version: UUID, **changes: Any) -> Wish:
        base: dict[str, Any] = {
            "setup": self.desk.setup(version), "method": Method.GRID, "names": ("days",), "count": 18,
        }  # fmt: skip
        return Wish(**(base | changes))

    async def done(self, item: Optimization) -> Optimization:
        assert await self.worker.run_next()
        return await self.service.get(item.id)

    async def search(self, version: UUID, **changes: Any) -> Report:
        found = await self.done(
            await self.service.ask(self.wish(version, **changes), by=OWNER, key=str(uuid4()))
        )
        assert found.result is not None, found.problem
        return found.result


def lab_with(closes: list[float], *, fast: bool = True) -> Lab:
    return Lab(desk_with(closes, fast=fast))


async def test_every_attempt_is_counted_and_shown() -> None:
    lab = lab_with(momentum(400, 11))
    version = await lab.desk.strategy(trend())
    report = await lab.search(version)
    assert [one.values for one in report.attempts] == [{"days": days} for days in range(3, 21)]
    assert report.trials == len(lab.desk.attempts.items) == 18
    assert report.best is not None
    scores = [one.score for one in report.attempts if one.score is not None]
    assert report.attempts[report.best].score == max(scores)
    assert {one.state for one in lab.desk.attempts.items.values()} == {TrialState.DONE}
    assert report.overfitting is not None
    assert report.overfitting.trials == 18
    assert report.walk is not None
    assert len(report.walk.steps) == 4
    assert report.steadiness is not None
    assert [item.name for item in report.influence] == ["days"]
    assert "18 attempts" in report.notes[-1]
    assert report.data
    # a second search over other settings counts on
    again = await lab.search(version, method=Method.RANDOM, count=5)
    assert (len(again.attempts), again.trials) == (5, 18)
    sure, before = again.deflated, lab.desk.trials
    for number in range(100):
        setup = replace(lab.desk.setup(version), start=date(2020, 1, 1) + timedelta(days=number))
        await before.begin(setup, uuid4())
    later = await lab.search(version, method=Method.RANDOM, count=5)
    assert later.trials == 118
    assert later.deflated is not None and sure is not None and later.deflated < sure


async def test_the_best_is_the_one_with_the_highest_score() -> None:
    lab = lab_with(noise(400, 5))
    report = await lab.search(await lab.desk.strategy(trend()))
    scores = [-9 if one.score is None else one.score for one in report.attempts]
    assert report.best == scores.index(max(scores))
    assert 0 < report.best < 17  # neither the first nor the last one


async def test_the_real_loop_shows_costs() -> None:
    lab = lab_with(momentum(200, 11), fast=False)
    report = await lab.search(await lab.desk.strategy(trend()), method=Method.RANDOM, count=2)
    for one in report.attempts:
        assert one.costs > 0
        assert one.trades > 0
        assert one.total_return is not None
        assert one.largest_fall is not None


async def test_failures_are_attempts_too(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = lab_with(momentum(400, 11))
    whole = lab.desk.tester.test

    async def breaks(setup: Any, tell: Any, **more: Any) -> Any:
        if setup.values["days"] % 2:
            raise OptimizeError("It cannot be tested.")
        return await whole(setup, tell, **more)

    monkeypatch.setattr(lab.desk.tester, "test", breaks)
    report = await lab.search(await lab.desk.strategy(trend()))
    assert report.trials == 18
    assert [one.problem for one in report.attempts].count("It cannot be tested.") == 9
    states = [one.state for one in lab.desk.attempts.items.values()]
    assert states.count(TrialState.FAILED) == 9
    assert report.steadiness is not None
    assert report.steadiness.better_than_zero == 0


async def test_a_few_lucky_trades_get_no_score() -> None:
    lab = lab_with(momentum(400, 11))
    version = await lab.desk.strategy(trend())
    lab.desk.tester.first = 380  # twenty days are left
    report = await lab.search(version)
    assert report.best is None
    assert report.deflated is None
    assert report.walk is None
    assert all(one.score is None and f"{FEWEST_TRADES} closed" in one.problem for one in report.attempts)
    assert report.notes[-1] == "No setting has a score."


@pytest.mark.parametrize("part", range(4))
async def test_the_best_setting_on_random_prices_does_not_pass(part: int) -> None:
    """Search among all 18 settings, then check the best one. The check knows about the search."""
    passed = 0
    for seed in range(1000 + 10 * part, 1010 + 10 * part):
        lab = lab_with(noise(500, seed))
        version = await lab.desk.strategy(trend())
        report = await lab.search(version)
        assert report.best is not None
        verdict = await lab.desk.check(version, report.attempts[report.best].values)
        assert verdict.trials == 18
        passed += verdict.passed
    assert passed <= 0.05 * 10


# ---- the final test ----


async def test_a_search_never_sees_the_kept_days() -> None:
    lab = lab_with(noise(100, 1))
    version = await lab.desk.strategy(trend())
    kept = in_new_york(lab.desk.clock.now()) - timedelta(days=365)
    wrong = lab.wish(version, setup=lab.desk.setup(version, end=kept))
    with pytest.raises(HoldoutError, match=str(kept)):
        await lab.service.ask(wrong, by=OWNER, key=KEY)
    good = await lab.service.ask(lab.wish(version), by=OWNER, key=KEY)
    queue: Any = lab.service.parts.store
    queue.items[good.id] = replace(good, setup=wrong)  # as if an older version of the app had allowed it
    found = await lab.done(good)
    assert found.state is State.FAILED
    assert "kept for the final test" in found.problem
    assert lab.desk.tester.asked == []
    assert lab.desk.attempts.items == {}


async def test_the_guard_of_the_backtester_ends_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = lab_with(noise(100, 1))
    asked = []

    async def refuses(setup: Any, *_: Any) -> None:
        asked.append(setup)
        raise HoldoutError("kept", code=ErrorCode.HOLDOUT_USED)

    monkeypatch.setattr(lab.desk.tester, "trial", refuses)
    item = await lab.service.ask(lab.wish(await lab.desk.strategy(trend())), by=OWNER, key=KEY)
    assert (await lab.done(item)).state is State.FAILED
    assert len(asked) == 1


async def test_no_search_after_the_final_test() -> None:
    """Optimize, check, final test. After that, nothing can be tuned."""
    lab = lab_with(momentum(600, 11))
    version = await lab.desk.strategy(trend())
    report = await lab.search(version)
    assert report.best is not None
    values = report.attempts[report.best].values
    asked = await lab.desk.service.ask(lab.desk.setup(version, values=values), by=OWNER, key=KEY)
    check = await lab.desk.done(asked)
    assert check.result is not None
    assert check.result.passed, check.result.gates
    waiting = await lab.service.ask(lab.wish(version), by=OWNER, key=KEY)
    final = await lab.desk.done(await lab.desk.service.ask_final(check.id, by=OWNER, key="the-final-one"))
    assert final.result is not None
    with pytest.raises(HoldoutError):
        await lab.desk.service.ask_final(check.id, by=OWNER, key="a-second-one")
    with pytest.raises(HoldoutError):
        await lab.service.ask(lab.wish(version), by=OWNER, key="one-more-search")
    late = await lab.done(waiting)
    assert late.state is State.FAILED
    assert "already made" in late.problem


# ---- walking forward ----


def test_walking_forward_by_hand() -> None:
    """The first setting is better for 60 days, the second one after that. The choice is always a bit late."""
    days = [date(2025, 1, 1) + timedelta(days=number) for number in range(120)]
    good, bad = (0.02, 0.01), (-0.02, -0.01)
    one = {day: (good if number < 60 else bad)[number % 2] for number, day in enumerate(days)}
    two = {day: (bad if number < 60 else good)[number % 2] for number, day in enumerate(days)}
    found = walk([({"days": 1}, one), ({"days": 2}, two)])
    assert found is not None
    assert [step.values["days"] for step in found.steps] == [1, 1, 1, 1]
    assert found.steps[0].first_day == days[61]
    assert found.steps[-1].last_day == days[-1]
    assert all(step.total_return < 0 for step in found.steps)
    total = 1.0
    for number in range(61, 120):
        total *= 1 + bad[number % 2]
    assert found.total_return == pytest.approx(total - 1)
    assert found.score < 0 < found.steps[0].score_before


def test_too_little_to_walk() -> None:
    days = [date(2025, 1, 1) + timedelta(days=number) for number in range(120)]
    line = {day: 0.01 for day in days}
    assert walk([]) is None
    assert walk([({"days": 1}, line)]) is None
    short = {day: 0.01 for day in days[:59]}
    assert walk([({"days": 1}, line), ({"days": 2}, short)]) is None


# ---- wishes ----


async def test_a_map_of_a_finished_search() -> None:
    lab = lab_with(momentum(400, 11))
    exit_line = {"indicator": "sma", "period": "$out"}
    number = {"type": "int", "default": 5, "min": 3, "max": 6, "step": 1}
    both = trend(exit=compare(CLOSE, "<", exit_line), parameters={"days": number, "out": number})
    version = await lab.desk.strategy(both)
    item = await lab.service.ask(lab.wish(version, names=("days", "out"), count=16), by=OWNER, key=KEY)
    with pytest.raises(OptimizeError, match="no result"):
        await lab.service.map(item.id, "days", "out")
    await lab.done(item)
    found = await lab.service.map(item.id, "days", "out")
    assert (found.across, found.down) == ((3, 4, 5, 6), (3, 4, 5, 6))
    assert all(cell is not None for row in found.cells for cell in row)


async def test_wrong_wishes_are_refused() -> None:
    lab = lab_with(noise(100, 1))
    version = await lab.desk.strategy(trend())
    today = in_new_york(lab.desk.clock.now())
    for wish, text in (
        (lab.wish(version, setup=lab.desk.setup(version, end=today)), "must be over"),
        (lab.wish(version, count=17), "18 settings"),
        (lab.wish(version, names=("nope",)), "nope"),
    ):
        with pytest.raises(OptimizeError, match=text):
            await lab.service.ask(wish, by=OWNER, key=KEY)
    item = await lab.service.ask(lab.wish(version), by=OWNER, key=KEY)
    assert [one.id for one in await lab.service.newest()] == [item.id]
    assert (await lab.service.stop(item.id)).state is State.STOPPED
    with pytest.raises(OptimizeError, match="already ended"):
        await lab.service.stop(item.id)
    with pytest.raises(OptimizeError, match="does not exist"):
        await lab.service.get(uuid4())
