"""Whatever goes wrong with a model, there is no signal. And a model can do nothing but give a number."""

import ast
import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest
from backtest_samples import CALENDAR
from ml_samples import ServedModel, served

import quantdesk.ml
from quantdesk.ml.model_store import ModelState, pack, unpack
from quantdesk.ml.models import Method
from quantdesk.ml.service import ModelParts
from quantdesk.ml.serving import Answer, ModelSignals


@pytest.fixture(scope="module")
def trained() -> ServedModel:
    """It learns once for all tests. Each test gets a copy."""
    return asyncio.run(served())


@pytest.fixture
def one(trained: ServedModel) -> ServedModel:
    return trained.copy()


async def test_a_good_model_gives_a_chance(one: ServedModel) -> None:
    answer = await one.now()
    assert answer.value is not None
    assert 0 < answer.value < 1
    assert answer.reason == ""
    assert answer.source == "model 1"
    assert answer.known_at == one.bars[-1].available_at
    # the pattern goes on from day to day, so the answer follows the last move
    assert (answer.value > 0.5) == (one.bars[-1].close > one.bars[-2].close)


async def test_a_model_that_is_late_gives_no_signal(
    one: ServedModel, caplog: pytest.LogCaptureFixture
) -> None:
    async def slow(model_id: UUID) -> bytes:
        await asyncio.sleep(5)
        return b""

    one.runs.numbers = slow  # type: ignore[method-assign]
    signals = one.signals(limit=timedelta(milliseconds=50))
    assert await signals.read(one.item, one.id, one.clock.now()) == Answer(
        None, "The model did not answer in time."
    )
    assert "MODEL_LATE" in str([getattr(record, "fields", "") for record in caplog.records])


async def test_old_prices_give_no_signal(one: ServedModel) -> None:
    del one.shelf.bars_of[one.item][-1]
    answer = await one.now()
    assert answer.value is None
    assert "are not there yet" in answer.reason


def _broken(one: ServedModel) -> None:
    async def numbers(model_id: UUID) -> bytes:
        return one.raw[:-1] + b"x"

    one.runs.numbers = numbers  # type: ignore[method-assign]


def _error(one: ServedModel) -> None:
    async def build(*_: object, **__: object) -> None:
        raise RuntimeError("secret words")

    one.shelf.build = build  # type: ignore[assignment,method-assign]


def _hole(one: ServedModel) -> None:
    make = one.shelf.build

    async def build(*args: Any, **more: Any) -> Any:
        table = await make(*args, **more)
        values = table.values.copy()
        values[-1, 0] = np.nan
        return replace(table, values=values)

    one.shelf.build = build  # type: ignore[method-assign]


def _state(state: ModelState) -> Callable[[ServedModel], None]:
    def change(one: ServedModel) -> None:
        one.runs.saved[one.id] = replace(one.runs.saved[one.id], state=state, reason="because")

    return change


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (_broken, "was changed"),
        (_error, "could not answer"),
        (_hole, "feature is not known"),
        (_state(ModelState.DRIFTED), "not used any more: because"),
        (_state(ModelState.RETIRED), "not used any more: because"),
        (lambda one: one.runs.saved.clear(), "does not exist"),
    ],
)
async def test_a_model_that_failed_gives_no_signal(
    one: ServedModel, fault: Callable[[ServedModel], None], reason: str
) -> None:
    fault(one)
    answer = await one.now()
    assert answer.value is None
    assert reason in answer.reason
    assert "secret" not in answer.reason


async def test_an_unknown_instrument_gets_no_signal(one: ServedModel) -> None:
    answer = await one.signals().read(uuid4(), one.id, one.clock.now())
    assert answer.value is None
    assert "did not learn from this instrument" in answer.reason


async def test_a_state_counts_at_once_but_the_answer_of_a_day_is_kept(one: ServedModel) -> None:
    signals = one.signals()
    first = await signals.read(one.item, one.id, one.clock.now())
    _error(one)  # not asked again on the same day
    assert await signals.read(one.item, one.id, one.clock.now()) == first
    _state(ModelState.RETIRED)(one)
    assert (await signals.read(one.item, one.id, one.clock.now())).value is None


async def test_after_a_failure_it_waits_and_then_tries_again(one: ServedModel) -> None:
    signals, build = one.signals(), one.shelf.build
    _error(one)
    assert (await signals.read(one.item, one.id, one.clock.now())).value is None
    one.shelf.build = build  # type: ignore[method-assign]
    assert (await signals.read(one.item, one.id, one.clock.now())).value is None
    one.clock.advance(timedelta(seconds=31))
    assert (await signals.read(one.item, one.id, one.clock.now())).value is not None


# ---- past days ----


async def test_past_days_see_only_what_was_known_then(one: ServedModel) -> None:
    pieces = unpack(one.raw, one.model.sha256)
    assert len(pieces) == 5  # before each of the four tests, and at the end
    day = _close_after(pieces[1].known_from)
    before = await one.signals().read(one.item, one.id, day)
    assert before.value is not None
    turned = [
        piece if place < 2 else replace(piece, starts=({**piece.starts[0], "weights": -one.weights},))
        for place, piece in enumerate(pieces)
    ]
    one.keep(*pack(turned))
    for number, bar in enumerate(one.bars):
        if bar.start > day:
            one.bars[number] = replace(bar, close=bar.close * 3, high=bar.high * 3)
    assert await one.signals().read(one.item, one.id, day) == before
    first = await one.signals().read(one.item, one.id, _close_after(pieces[0].known_from, days=-3))
    assert first.value is None
    assert "knew nothing yet" in first.reason


async def test_in_a_test_on_past_days_a_failure_is_loud(one: ServedModel) -> None:
    _error(one)
    with pytest.raises(RuntimeError):
        await one.signals().read(one.item, one.id, one.clock.now() - timedelta(days=30))


async def test_past_days_are_read_once(one: ServedModel) -> None:
    signals, end = one.signals(), one.clock.now() - timedelta(days=30)
    await signals.read(one.item, one.id, end)
    _error(one)
    assert (await signals.read(one.item, one.id, end - timedelta(days=20))).value is not None


def _close_after(moment: datetime, days: int = 10) -> datetime:
    return CALENDAR.next_session(moment + timedelta(days=days)).closes


# ---- networks and agents ----


@pytest.mark.parametrize("method", [Method.LSTM, Method.PPO])
async def test_networks_and_agents_are_served_too(method: Method, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quantdesk.ml.rl_agents._STEPS", 600)
    monkeypatch.setattr("quantdesk.ml.neural._MOST_ROUNDS", 2)
    found = await served(method, passes=True)
    answer = await found.now()
    assert answer.value is not None, answer.reason
    assert 0 <= answer.value <= 1
    if method is Method.PPO:
        assert (answer.value * 5) == round(answer.value * 5)  # the part of the five starts
    assert len(unpack(found.raw, found.model.sha256)[-1].starts) == 5


# ---- a model cannot send an order ----


def test_a_model_knows_no_orders() -> None:
    """The list of `docs/STRUCTURE.md`. Nothing in it can send, approve or size an order."""
    allowed = {"core", "history", "features", "parameters", "costs", "validation", "performance", "ml"}
    folder = Path(quantdesk.ml.__file__).parent
    for path in folder.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            names += [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            for name in names:
                if name.startswith("quantdesk."):
                    assert name.split(".")[1] in allowed, f"{path.name} uses {name}"


def test_a_model_gets_nothing_that_could_send_an_order() -> None:
    """These are all the parts that the wiring gives to it."""
    assert set(ModelParts.__dataclass_fields__) == {
        "store", "features", "history", "fees", "clock", "marks", "false_passes", "code_version",
    }  # fmt: skip


def test_the_only_thing_that_can_be_asked_is_an_answer() -> None:
    assert [name for name in dir(ModelSignals) if not name.startswith("_")] == ["read"]
    assert set(Answer.__dataclass_fields__) == {"value", "reason", "known_at", "source"}
