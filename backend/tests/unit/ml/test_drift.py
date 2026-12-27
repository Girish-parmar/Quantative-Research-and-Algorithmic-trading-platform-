"""If the inputs or the results change, the model is stopped and the owner is told."""

import asyncio
import logging
from dataclasses import replace
from decimal import Decimal as D

import numpy as np
import pytest
from ml_samples import ServedModel, served

from quantdesk.history.errors import NoHistoryError
from quantdesk.ml.drift import RESULT_DAYS, ModelWatch
from quantdesk.ml.model_store import ModelState
from quantdesk.ml.models import Method


@pytest.fixture(scope="module")
def trained() -> ServedModel:
    """It learns once for all tests. Each test gets a copy."""
    return asyncio.run(served())


@pytest.fixture
def one(trained: ServedModel) -> ServedModel:
    return trained.copy()


def redraw(one: ServedModel, moves: list[float]) -> None:
    """The newest bars get other prices. Each opens where the one before it closed."""
    first = len(one.bars) - len(moves)
    price = float(one.bars[first - 1].close)
    for place, move in enumerate(moves, first):
        before, price = price, price * (1 + move)
        low, high = sorted((before, price))
        one.bars[place] = replace(
            one.bars[place], open=D(f"{before:.4f}"), close=D(f"{price:.4f}"), low=D(f"{low - 1:.4f}"),
            high=D(f"{high + 1:.4f}"),
        )  # fmt: skip


async def test_as_long_as_nothing_changes_it_stays(one: ServedModel) -> None:
    watch = ModelWatch(one.parts, one.runs)
    assert await watch.look() == []
    assert (await one.now()).value is not None


async def test_other_inputs_stop_the_model(one: ServedModel) -> None:
    random = np.random.default_rng(1)
    redraw(one, random.normal(0, 0.05, 120).tolist())  # about five times as wild as before
    watch = ModelWatch(one.parts, one.runs)
    (stopped,) = await watch.look()
    assert stopped.state is ModelState.DRIFTED
    assert "The feature one_day is not as it was" in stopped.reason
    assert stopped.changed_at == one.clock.now()
    answer = await one.now()
    assert answer.value is None
    assert "not as it was" in answer.reason
    one.runs.saved[one.id] = replace(stopped, reason="told before")
    assert await watch.look() == []  # it is told once
    assert one.model.reason == "told before"


async def test_worse_results_stop_the_model(one: ServedModel) -> None:
    """The moves are as large as before, but now each one is followed by the opposite."""
    line, move = [], 0.01
    for step in np.random.default_rng(2).normal(0, 0.007, RESULT_DAYS + 20):
        move = -0.75 * move + float(step)
        line.append(move)
    redraw(one, line)
    model = one.model
    loose = tuple(replace(shape, limit=99.0) for shape in model.shapes)
    one.runs.saved[one.id] = replace(model, shapes=loose)
    (stopped,) = await ModelWatch(one.parts, one.runs).look()
    assert "surely worse than the dummy" in stopped.reason


async def test_an_agent_that_loses_is_stopped_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quantdesk.ml.rl_agents._STEPS", 600)
    one = await served(Method.PPO, passes=True)
    loose = tuple(replace(shape, limit=99.0) for shape in one.model.shapes)
    one.runs.saved[one.id] = replace(one.model, shapes=loose)
    watch = ModelWatch(one.parts, one.runs)
    monkeypatch.setattr("quantdesk.ml.drift.hold", lambda starts, x: [[1] * len(x) for _ in starts])
    assert await watch.look() == []
    redraw(one, np.random.default_rng(1).normal(-0.01, 0.005, RESULT_DAYS).tolist())
    (stopped,) = await watch.look()
    assert "surely worse than doing nothing" in stopped.reason
    one.runs.saved[one.id] = replace(stopped, state=ModelState.ACTIVE)
    redraw(one, np.random.default_rng(1).normal(0.01, 0.005, RESULT_DAYS).tolist())
    monkeypatch.setattr("quantdesk.ml.drift.hold", lambda starts, x: [[0] * len(x) for _ in starts])
    (stopped,) = await watch.look()
    assert "surely worse than holding" in stopped.reason


async def test_a_model_that_cannot_be_checked_is_named(
    one: ServedModel, caplog: pytest.LogCaptureFixture
) -> None:
    async def build(*_: object, **__: object) -> None:
        raise NoHistoryError("There are no prices.")

    one.shelf.build = build  # type: ignore[assignment,method-assign]
    with caplog.at_level(logging.WARNING):
        assert await ModelWatch(one.parts, one.runs).look() == []
    assert "model.not_checked" in caplog.text
    assert one.model.state is ModelState.ACTIVE


async def test_with_too_few_new_days_only_the_inputs_are_compared(one: ServedModel) -> None:
    one.bars[:] = one.bars[:32]
    redraw(one, [0.02 * (-1) ** number for number in range(30)])  # always the opposite of the day before
    loose = tuple(replace(shape, limit=99.0) for shape in one.model.shapes)
    one.runs.saved[one.id] = replace(one.model, shapes=loose)
    assert await ModelWatch(one.parts, one.runs).look() == []
