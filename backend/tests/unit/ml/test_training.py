"""Models are compared on later days with a dummy, and luck does not count."""

import tomllib
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
from backtest_samples import noise
from hypothesis import given, settings
from hypothesis import strategies as st
from ml_samples import OWNER, SPECS, ModelDesk
from sklearn.metrics import roc_auc_score
from validation_samples import momentum

from quantdesk.core.errors import ErrorCode
from quantdesk.features.models import Leak
from quantdesk.ml.errors import LeakError, ModelInputError
from quantdesk.ml.labels import LabelKind, LabelSpec
from quantdesk.ml.models import Method, RunState
from quantdesk.ml.service import FEWEST_ROWS, advantage, folds, needed_sureness, order

GATES = Path(__file__).parents[4] / "config/gates.toml"
CLASSIC = (Method.LOGISTIC, Method.FOREST, Method.BOOSTING)


# ---- time ----


@settings(max_examples=80, deadline=None)
@given(st.integers(40, 120), st.integers(1, 4), st.integers(1, 25), st.integers(2, 5), st.integers(0, 10**6))
def test_training_answers_end_before_the_test_starts(
    days: int, items: int, longest: int, parts: int, seed: int
) -> None:
    random = np.random.default_rng(seed)
    begins = np.repeat(np.arange(days, dtype=np.float64), items)
    ends = begins + random.integers(1, longest + 1, len(begins))
    found = list(folds(begins, ends, parts))
    assert len(found) == parts
    tested: list[int] = []
    for train, test in found:
        first = begins[test].min()
        assert (ends[train] < first).all()
        possible = np.flatnonzero(ends < first)
        assert train.tolist() == possible.tolist()  # and nothing is left out without need
        tested += test.tolist()
    assert tested == list(range(tested[0], len(begins)))
    assert tested[0] == days // 2 * items


async def test_every_part_says_until_when_it_learned() -> None:
    report = await ModelDesk(momentum(500, 1), momentum(500, 2)).report(label=LabelSpec(bars=10))
    assert len(report.periods) == 4
    for period in report.periods:
        assert period.learned_until < period.first
        assert period.first <= period.last
    assert all(a.last < b.first for a, b in zip(report.periods, report.periods[1:], strict=False))
    assert report.periods[0].train_rows < report.periods[-1].train_rows


async def test_later_prices_change_no_earlier_test() -> None:
    """The first of the four tests gives the same score, whatever comes after its answers."""
    one = momentum(500, 1)
    two = [*one[:400], *momentum(500, 9)[400:]]
    first, second = await ModelDesk(one).report(), await ModelDesk(two).report()
    assert first.lines[1].by_period[0] == second.lines[1].by_period[0]
    assert first.lines[1].by_period[-1] != second.lines[1].by_period[-1]


# ---- the comparison ----


async def test_a_dummy_is_always_there_and_first() -> None:
    desk = ModelDesk(momentum(400, 3))
    for methods in ((Method.LOGISTIC,), (Method.DUMMY, Method.LOGISTIC), CLASSIC):
        report = await desk.report(methods=methods)
        assert report.lines[0].method is Method.DUMMY
        assert [line.method for line in report.lines[1:]] == [m for m in methods if m is not Method.DUMMY]
        assert report.lines[0].better is None
        assert report.lines[0].score.auc == pytest.approx(0.5, abs=0.1)


async def test_a_planted_pattern_is_found() -> None:
    report = await ModelDesk(momentum(900, 3)).report(methods=CLASSIC)
    assert [line.passed for line in report.lines] == [False, True, True, True]
    assert report.best is not None
    best = next(line for line in report.lines if line.method is report.best)
    assert best.score.log_loss == min(line.score.log_loss for line in report.lines)
    assert best.score.right > 0.6


async def test_random_prices_give_no_edge() -> None:
    report = await ModelDesk(noise(900, 5), noise(900, 6)).report(methods=CLASSIC)
    assert not any(line.passed for line in report.lines)
    assert report.best is None
    assert any("No model was better than the dummy" in note for note in report.notes)


async def test_random_prices_almost_never_pass() -> None:
    """The rule of the owner: 200 made-up histories, and at most 5% may pass."""
    marks = tomllib.loads(GATES.read_text())["random_data_test"]
    lucky = 0
    for number in range(marks["runs"]):
        found = await ModelDesk(noise(320, 1000 + number)).report(label=LabelSpec(bars=3))
        lucky += found.best is not None
    assert lucky <= marks["runs"] * marks["max_false_pass_rate"]


async def test_every_attempt_makes_it_harder() -> None:
    desk = ModelDesk(momentum(400, 3))
    first = await desk.report()
    again = await desk.report()  # the same thing once more is no new attempt
    assert first.attempts == again.attempts == 1
    more = await desk.report(methods=CLASSIC)
    assert more.attempts == 3
    other = await desk.report(label=LabelSpec(bars=2))
    assert other.attempts == 4
    one = ModelDesk(momentum(400, 3), momentum(400, 4))
    keys = tuple(one.shelf.bars_of)
    assert (await one.report(instrument_ids=keys[:1])).attempts == 1
    assert (await one.report(instrument_ids=keys[1:])).attempts == 1  # another instrument is another question
    assert (await one.report(instrument_ids=keys)).attempts == 3
    assert first.needed == needed_sureness(1, 2.0, 0.05) == 2.0
    assert more.needed == pytest.approx(2.128, abs=1e-3)
    assert needed_sureness(100, 2.0, 0.05) == pytest.approx(3.2905, abs=1e-3)
    assert any("4 attempts" in note for note in other.notes)


def test_the_advantage_by_hand() -> None:
    gains = np.array([0.1, 0.3, 0.2, 0.4])
    mean, sure = advantage(gains, 0)
    assert mean == pytest.approx(0.25)
    assert sure == pytest.approx(0.25 / np.sqrt(np.mean((gains - 0.25) ** 2) / 4))
    middle = gains - 0.25
    one = (middle[1:] * middle[:-1]).sum() / 4
    spread = np.mean(middle**2) + 2 * 0.5 * one
    assert advantage(gains, 1)[1] == pytest.approx(0.25 / np.sqrt(spread / 4))
    assert advantage(np.zeros(30), 3) == (0.0, 0.0)
    assert advantage(np.full(30, 1e-16) * np.arange(1, 31), 0)[1] == 0  # only rounding


def test_the_order_says_the_same_as_the_library() -> None:
    random = np.random.default_rng(1)
    chance, y = random.integers(0, 20, 500) / 20, random.integers(0, 2, 500).astype(np.float64)
    assert order(chance, y) == pytest.approx(roc_auc_score(y, chance))
    assert order(chance, np.ones(500)) is None
    assert order(chance, np.zeros(500)) is None


def test_days_that_share_an_answer_do_not_count_double() -> None:
    """Averages of ten days in a row look sure if one forgets that they are nearly the same number."""
    random = np.random.default_rng(1)
    naive = careful = 0
    for _ in range(400):
        line = np.convolve(random.normal(0, 1, 409), np.ones(10) / 10, "valid")
        naive += advantage(line, 0)[1] > 2
        careful += advantage(line, 10)[1] > 2
    assert naive > 60
    assert careful < 32


async def test_a_barrier_works_too() -> None:
    report = await ModelDesk(momentum(700, 4)).report(label=LabelSpec(LabelKind.BARRIER, bars=5))
    assert 0.3 < report.up_share < 0.7
    assert report.lines[1].passed


# ---- wishes ----


async def test_wrong_wishes_are_refused() -> None:
    desk = ModelDesk(momentum(400, 3))
    one = next(iter(desk.shelf.bars_of))
    wrongs: list[tuple[dict[str, Any], str]] = [
        ({"instrument_ids": ()}, "between 1 and"), ({"instrument_ids": (one, one)}, "twice"),
        ({"methods": ()}, "at least one"), ({"methods": (Method.DUMMY,)}, "at least one"),
        ({"methods": (Method.FOREST, Method.FOREST)}, "twice"),
        ({"features": ()}, "feature"), ({"features": (SPECS[0], SPECS[0])}, "twice"),
        ({"prices": "raw"}, "adjusted"), ({"start": desk.wish().end}, "ends before"),
        ({"parts": 1}, "parts"), ({"seed": -1}, "seed"),
    ]  # fmt: skip
    for wrong, text in wrongs:
        with pytest.raises(ModelInputError, match=text):
            await desk.service.ask(desk.wish(**wrong), by=OWNER, key=str(uuid4()))
    assert not desk.runs.items


async def test_the_last_year_is_kept_away() -> None:
    """Those prices belong to the final test of the strategy that will use the model."""
    desk = ModelDesk(momentum(400, 3))
    today = desk.clock.now().date()
    with pytest.raises(LeakError) as error:
        await desk.service.ask(desk.wish(end=today), by=OWNER, key="a-long-key")
    assert error.value.code is ErrorCode.HOLDOUT_USED


async def test_a_run_is_kept_and_can_be_stopped() -> None:
    desk = ModelDesk(momentum(400, 3))
    item = await desk.service.ask(desk.wish(), by=OWNER, key="a-long-key")
    assert await desk.service.ask(desk.wish(), by=OWNER, key="a-long-key") == item
    with pytest.raises(ModelInputError, match="already used"):
        await desk.service.ask(desk.wish(seed=2), by=OWNER, key="a-long-key")
    assert (await desk.service.stop(item.id)).state is RunState.STOPPED
    assert not await desk.worker.run_next()
    with pytest.raises(ModelInputError, match="already ended"):
        await desk.service.stop(item.id)
    with pytest.raises(ModelInputError) as missing:
        await desk.service.get(uuid4())
    assert missing.value.code is ErrorCode.INPUT_NOT_FOUND
    assert await desk.service.newest() == [await desk.service.get(item.id)]


async def test_a_run_that_is_stopped_in_the_middle_ends() -> None:
    desk = ModelDesk(momentum(400, 3))
    item = await desk.service.ask(desk.wish(), by=OWNER, key="a-long-key")
    tell = desk.runs.tell

    async def stop_first(run_id: Any, progress: float, now: Any) -> bool:
        await desk.runs.stop(run_id, now)
        return await tell(run_id, progress, now)

    desk.runs.tell = stop_first  # type: ignore[method-assign]
    assert await desk.worker.run_next()
    assert (await desk.service.get(item.id)).state is RunState.STOPPED


async def test_what_goes_wrong_is_said() -> None:
    desk = ModelDesk(momentum(400, 3))
    desk.shelf.leaks = [Leak("one_day", desk.clock.now(), "it changed later")]
    assert "one_day uses the future" in (await desk.run()).problem
    short = await ModelDesk(momentum(80, 3)).run()
    assert short.state is RunState.FAILED
    assert str(FEWEST_ROWS) in short.problem
    rising = await ModelDesk([100 * 1.01**n for n in range(400)]).run()
    assert "same answer" in rising.problem

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("secret detail")

    desk.shelf.leaks = []
    desk.shelf.build = broken  # type: ignore[method-assign]
    failed = await desk.run()
    assert failed.state is RunState.FAILED
    assert "secret" not in failed.problem


async def test_rows_without_a_value_are_left_out() -> None:
    report = await ModelDesk(momentum(400, 3)).report()
    assert report.rows == 400 - 5 - 1  # five days for the longest feature, and the last has no answer
    assert report.names == ("one_day", "five_days")
    assert all(report.data.values())
