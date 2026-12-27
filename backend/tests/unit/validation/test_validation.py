"""Random prices do not pass, a real edge does, and the final test is made once."""

import tomllib
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import noise
from validation_samples import MARKS, OWNER, Desk, desk_with, momentum, trend, without_parameters

from quantdesk.backtest.models import Kind, State, in_new_york
from quantdesk.backtest.repository import JobQueue
from quantdesk.core.errors import ErrorCode
from quantdesk.validation.errors import HoldoutError, ValidationError
from quantdesk.validation.models import Purpose, Subject, TrialState

GATES = tomllib.loads((Path(__file__).resolve().parents[4] / "config/gates.toml").read_text())
KEY = "a-key-of-a-person"


@pytest.mark.parametrize("part", range(4))
async def test_random_prices_pass_no_more_often_than_allowed(part: int) -> None:
    """The fast version has no costs, so it passes at least as often as the real one."""
    marks = GATES["random_data_test"]
    runs = marks["runs"] // 4
    passed = 0
    for seed in range(part * runs, (part + 1) * runs):
        desk = desk_with(noise(500, seed), fast=True)
        passed += (await desk.check(await desk.strategy(trend()))).passed
    assert passed <= marks["max_false_pass_rate"] * runs


async def test_a_planted_edge_passes() -> None:
    desk = desk_with(momentum(600, 11))
    version = await desk.strategy(trend())
    verdict = await desk.check(version)
    assert [gate.name for gate in verdict.gates if not gate.passed] == []
    assert verdict.passed
    assert verdict.trials == 3  # this one, and one step to each side
    assert [line.multiple for line in verdict.costs] == [0, 1, 2, 3]
    returns = [line.total_return or 0 for line in verdict.costs]
    assert returns == sorted(returns, reverse=True)
    assert len(set(returns)) == 4
    assert [item.values for item in verdict.beside] == [{"days": 4}, {"days": 6}]
    assert verdict.fees > 0
    assert verdict.slippage > 0
    assert verdict.outcomes is not None
    assert verdict.outcomes.loses < 0.05
    assert desk.queue.told == sorted(desk.queue.told)
    assert 0 < desk.queue.told[0] < desk.queue.told[-1] < 1


async def test_the_same_result_fails_after_many_attempts() -> None:
    """Other settings before it count too, in every version of the strategy."""
    strategy, closes = uuid4(), momentum(130, 3, 0.4)
    alone, many = desk_with(closes, fast=True), desk_with(closes, fast=True)
    one = await alone.check(await alone.strategy(trend(), strategy))
    before = await many.strategy(trend(name="Before"), strategy)
    for days in range(3, 21):
        trial = await many.trials.begin(many.setup(before, values={"days": days}), uuid4())
        await many.trials.end(trial, None, "no result")
    two = await many.check(await many.strategy(trend(), strategy))
    assert (one.trials, two.trials) == (3, 21)

    def sure(verdict: Any) -> float:
        return float(next(gate.value for gate in verdict.gates if gate.name == "deflated_sharpe"))

    assert sure(two) < sure(one)
    assert one.metrics == two.metrics


async def test_a_repeated_test_is_the_same_attempt() -> None:
    desk = desk_with(noise(200, 1), fast=True)
    version = await desk.strategy(trend())
    assert (await desk.check(version)).trials == 3
    assert (await desk.check(version, {"days": 5})).trials == 3
    assert (await desk.check(version, {"days": 6})).trials == 4
    (first, *_) = desk.attempts.items.values()
    assert first.state is TrialState.DONE
    assert first.returns is not None
    assert first.data is not None
    await desk.trials.end(first.id, None, "later it broke")
    assert desk.attempts.items[first.id] == first
    with pytest.raises(RuntimeError):
        await desk.trials.end(uuid4(), None, "")


async def test_rules_without_a_number_cannot_show_that_they_are_steady() -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    verdict = await desk.check(await desk.strategy(without_parameters()))
    assert {gate.name for gate in verdict.gates if not gate.passed} == {"neighbours", "overfitting"}
    assert "No parameter" in verdict.notes[-1]


async def test_a_step_that_leaves_the_range_or_fails_is_no_help(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    version = await desk.strategy(trend())
    verdict = await desk.check(version, {"days": 3})
    assert [item.values for item in verdict.beside] == [{"days": 4}]
    whole = desk.tester.test

    async def breaks(setup: Any, tell: Any, **more: Any) -> Any:
        if setup.values.get("days") == 9:
            raise ValidationError("It cannot be tested.")
        return await whole(setup, tell, **more)

    monkeypatch.setattr(desk.tester, "test", breaks)
    verdict = await desk.check(version, {"days": 10})
    (low, high) = verdict.beside
    assert (low.total_return, low.problem) == (None, "It cannot be tested.")
    assert high.total_return is not None
    gate = next(gate for gate in verdict.gates if gate.name == "neighbours")
    assert (gate.value, gate.passed) == (0.5, False)


async def test_the_result_at_higher_costs_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    whole = desk.tester.test

    async def dear(setup: Any, tell: Any, **more: Any) -> Any:
        found = await whole(setup, tell, **more)
        if setup.cost_multiple != MARKS.profitable_at_cost_multiple:
            return found
        return replace(found, metrics=replace(found.metrics, total_return=-0.01))

    monkeypatch.setattr(desk.tester, "test", dear)
    verdict = await desk.check(await desk.strategy(trend()))
    assert [gate.name for gate in verdict.gates if not gate.passed] == ["higher_costs"]


# ---- the final test ----


async def passed_check(desk: Desk, version: Any = None) -> Any:
    version = version or await desk.strategy(trend())
    asked = await desk.service.ask(desk.setup(version), by=OWNER, key=str(uuid4()))
    found = await desk.done(asked)
    assert found.result is not None
    assert found.result.passed
    return found


async def test_a_model_that_saw_the_final_days_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    check = await passed_check(desk)
    version = check.setup.setup.version_id
    period = await desk.service.period(version)
    assert period is not None
    about, last = desk.service.parts.subjects.about, period.first_day - timedelta(days=1)

    async def with_model(version_id: UUID, values: Mapping[str, object]) -> Subject:
        return replace(await about(version_id, values), models_until=last)

    monkeypatch.setattr(desk.service.parts.subjects, "about", with_model)
    asked = await desk.service.ask_final(check.id, by=OWNER, key=KEY)
    last += timedelta(days=1)  # one day more is one too many
    with pytest.raises(HoldoutError, match="would know a part of it"):
        await desk.service.ask_final(check.id, by=OWNER, key="another-key")
    late = await desk.done(asked)
    assert late.state is State.FAILED
    assert "would know a part of it" in late.problem
    still = await desk.service.period(version)
    assert still is not None
    assert still.used_by is None  # the final test is not used up


async def test_the_final_test_is_made_once() -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    check = await passed_check(desk)
    version = check.setup.setup.version_id
    assert not await desk.service.proven(version, {})
    asked = await desk.service.ask_final(check.id, by=OWNER, key=KEY)
    period = await desk.service.period(version)
    assert period is not None
    assert (asked.setup.setup.start, asked.setup.setup.end) == (period.first_day, period.last_day)
    assert asked.setup.purpose is Purpose.FINAL
    second = await desk.service.ask_final(check.id, by=OWNER, key="asked-before-the-first-ran")
    final = await desk.done(asked)
    assert final.result is not None
    assert final.result.passed
    assert final.result.trials == 3  # it is no search, so it is no attempt
    late = await desk.done(second)
    assert late.state is State.FAILED
    assert "already made" in late.problem
    with pytest.raises(HoldoutError) as refused:
        await desk.service.ask_final(check.id, by=OWNER, key="a-second-final")
    assert refused.value.code is ErrorCode.HOLDOUT_USED
    with pytest.raises(HoldoutError):
        await desk.service.ask(desk.setup(version), by=OWNER, key="a-new-check")
    # only this version with these values is proven
    assert await desk.service.shows(final.id, version)
    assert not await desk.service.shows(check.id, version)
    assert not await desk.service.shows(final.id, uuid4())
    assert not await desk.service.shows(uuid4(), version)
    assert await desk.service.proven(version, {"days": 5})
    assert not await desk.service.proven(version, {"days": 6})
    strategy = desk.strategies.versions[version].strategy_id
    assert not await desk.service.proven(await desk.strategy(trend(name="Two"), strategy), {})


async def test_a_final_test_that_fails_proves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    check = await passed_check(desk)
    whole = desk.tester.test

    async def loses(setup: Any, tell: Any, **more: Any) -> Any:
        found = await whole(setup, tell, **more)
        return replace(found, metrics=replace(found.metrics, total_return=-0.01))

    monkeypatch.setattr(desk.tester, "test", loses)
    final = await desk.done(await desk.service.ask_final(check.id, by=OWNER, key=KEY))
    assert final.result is not None
    assert [gate.name for gate in final.result.gates if not gate.passed] == ["final_return"]
    version = check.setup.setup.version_id
    assert not await desk.service.shows(final.id, version)
    assert not await desk.service.proven(version, {})


async def test_a_copy_of_the_strategy_gets_no_second_final_test() -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    first = await passed_check(desk)
    await desk.done(await desk.service.ask_final(first.id, by=OWNER, key=KEY))
    copied = trend(name="A copy")
    copied["parameters"]["days"]["default"] = 6
    copy = await passed_check(desk, await desk.strategy(copied))
    again = await desk.done(await desk.service.ask_final(copy.id, by=OWNER, key="for-the-copy"))
    assert again.state is State.FAILED
    assert "same rules" in again.problem
    other = await passed_check(desk, await desk.strategy(trend(limits={"max_entries_per_day": 4})))
    found = await desk.done(await desk.service.ask_final(other.id, by=OWNER, key="for-another"))
    assert found.result is not None
    assert "used the same prices before: 1" in found.result.notes[-1]


async def test_the_lock_is_taken_before_the_prices_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    check = await passed_check(desk)
    whole = desk.tester.test

    async def breaks(setup: Any, tell: Any, *, take: Any = None) -> Any:
        await whole(setup, tell, take=take)
        raise RuntimeError("the power failed")

    monkeypatch.setattr(desk.tester, "test", breaks)
    failed = await desk.done(await desk.service.ask_final(check.id, by=OWNER, key=KEY))
    assert failed.state is State.FAILED
    with pytest.raises(HoldoutError):
        await desk.service.ask_final(check.id, by=OWNER, key="once-more")


async def test_the_final_test_needs_a_check_that_was_passed() -> None:
    desk = desk_with(noise(300, 2), fast=True)
    asked = await desk.service.ask(desk.setup(await desk.strategy(trend())), by=OWNER, key=KEY)
    for _ in range(2):  # before it is done, and after it failed
        with pytest.raises(ValidationError, match="was passed"):
            await desk.service.ask_final(asked.id, by=OWNER, key="too-early")
        await desk.worker.run_next()
    with pytest.raises(ValidationError, match="does not exist"):
        await desk.service.ask_final(uuid4(), by=OWNER, key="for-nothing")


async def test_new_marks_or_limits_need_a_new_check(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = desk_with(momentum(600, 11), fast=True)
    check = await passed_check(desk)
    final = await desk.done(await desk.service.ask_final(check.id, by=OWNER, key=KEY))
    version = check.setup.setup.version_id
    stricter = MARKS.model_copy(update={"min_closed_trades": 40})
    for name, value in (("marks", stricter), ("limits_hash", "others")):
        with monkeypatch.context() as patch:
            parts: Any = {f: getattr(desk.service.parts, f) for f in desk.service.parts.__slots__}
            patch.setattr(desk.service, "parts", type(desk.service.parts)(**(parts | {name: value})))
            assert not await desk.service.shows(final.id, version)
            assert not await desk.service.proven(version, {})
            with pytest.raises(ValidationError, match="have changed"):
                await desk.service.ask_final(check.id, by=OWNER, key="old-marks")


async def test_research_never_reaches_the_kept_days() -> None:
    desk = desk_with(noise(200, 1), fast=True)
    version = await desk.strategy(trend())
    assert await desk.service.period(version) is None  # looking fixes nothing
    today = in_new_york(desk.clock.now())
    kept = today - timedelta(days=365)
    good = desk.setup(version, end=kept - timedelta(days=1))
    await desk.service.ask(good, by=OWNER, key=KEY)
    with pytest.raises(HoldoutError, match=str(kept)):
        await desk.service.ask(desk.setup(version, end=kept), by=OWNER, key="one-day-more")
    desk.clock.advance(timedelta(days=100))  # later the days stay the same
    with pytest.raises(HoldoutError):
        await desk.service.ask(desk.setup(version, end=kept), by=OWNER, key="a-bit-later")


async def test_wrong_wishes_are_refused() -> None:
    desk = desk_with(noise(200, 1), fast=True)
    version = await desk.strategy(trend())
    today = desk.clock.now().date()
    changes: Any
    for changes in ({"kind": Kind.FAST}, {"cost_multiple": D(0)}, {"end": today}):
        with pytest.raises(ValidationError):
            await desk.service.ask(desk.setup(version, **changes), by=OWNER, key=KEY)
    item = await desk.service.ask(desk.setup(version), by=OWNER, key=KEY)
    assert (await desk.service.stop(item.id)).state is State.STOPPED
    with pytest.raises(ValidationError, match="already ended"):
        await desk.service.stop(item.id)
    assert [found.id for found in await desk.service.newest()] == [item.id]
    assert not await desk.worker.run_next()


def test_the_queue_in_memory_has_what_the_table_has() -> None:
    names = {name for name in vars(JobQueue) if not name.startswith("_")}
    assert names <= set(dir(desk_with([1.0, 2.0]).queue))
