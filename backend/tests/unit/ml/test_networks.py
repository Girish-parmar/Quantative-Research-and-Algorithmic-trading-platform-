"""A network has to earn its place: five seeds, and better than the best classic model."""

import numpy as np
import pytest
from backtest_samples import noise
from ml_samples import ModelDesk
from validation_samples import momentum

from quantdesk.ml.models import CLASSIC, SEEDS, Array, Method, MethodLine, Samples
from quantdesk.ml.service import Said, judge

NETWORK = Method.FORWARD


async def test_five_seeds_are_reported_and_classic_models_are_always_there() -> None:
    report = await ModelDesk(momentum(600, 3)).report(methods=(NETWORK,))
    assert [line.method for line in report.lines] == [Method.DUMMY, *CLASSIC, NETWORK]
    network = report.lines[-1]
    assert len(network.seeds) == SEEDS == 5
    assert len({score.log_loss for score in network.seeds}) == 5
    assert not any(line.seeds for line in report.lines[:-1])
    classic = min(report.lines[1:-1], key=lambda line: line.score.log_loss)
    assert network.rival is classic.method
    assert report.attempts == 4  # the classic models that came with it count too


async def test_a_network_that_only_beats_the_dummy_does_not_continue() -> None:
    """The planted pattern is a straight line, so nothing can be better than the logistic regression."""
    report = await ModelDesk(momentum(600, 3)).report(methods=(NETWORK,))
    network = report.lines[-1]
    assert network.sureness is not None
    assert network.sureness > report.needed
    assert not network.passed
    assert report.best in CLASSIC
    assert any("forward was not better than" in note for note in report.notes)


async def test_random_prices_give_no_network() -> None:
    report = await ModelDesk(noise(500, 5)).report(methods=(NETWORK, Method.LSTM))
    assert not any(line.passed for line in report.lines)


def world(count: int = 400) -> tuple[Samples, Array]:
    """`truth` is the real chance on each day."""
    random = np.random.default_rng(1)
    truth: Array = np.where(random.random(count) < 0.5, 0.2, 0.8)
    y = (random.random(count) < truth).astype(np.float64)
    begins = np.arange(count, dtype=np.float64)
    return Samples(truth[:, None, None], y, begins, begins + 1, np.zeros(count, dtype=np.intp)), truth


def verdict(classic: Array, network: Array) -> MethodLine:
    data, truth = world()
    everything = np.arange(len(truth))
    said = [
        Said(Method.DUMMY, [np.full((1, len(truth)), 0.5)]),
        Said(Method.LOGISTIC, [classic]),
        Said(NETWORK, [network]),
    ]
    return judge(data, [everything], said, 1, 2.0)[-1]


def test_the_rules_for_a_network() -> None:
    truth = world()[1]
    weak, strong = 0.5 + (truth - 0.5) / 4, truth
    classic = weak[None]
    good = verdict(classic, np.tile(strong, (5, 1)))
    assert good.passed
    assert good.rival is Method.LOGISTIC
    assert (good.rival_sureness or 0) > 2
    same = verdict(classic, np.tile(weak, (5, 1)))
    assert not same.passed
    assert same.rival_sureness == 0


def test_one_lucky_seed_is_not_enough() -> None:
    """The average mistake of all five counts, so four bad ones cannot hide behind a good one."""
    truth = world()[1]
    weak = 0.5 + (truth - 0.5) / 4
    bad = 1 - truth
    found = verdict(weak[None], np.stack([truth, bad, bad, bad, bad]))
    assert found.seeds[0].log_loss < found.seeds[1].log_loss
    assert not found.passed


@pytest.mark.parametrize("method", [Method.LSTM, Method.TRANSFORMER])
async def test_the_others_run_through_the_same_way(method: Method) -> None:
    report = await ModelDesk(momentum(330, 3)).report(methods=(method,), parts=2)
    assert len(report.lines[-1].seeds) == 5
    assert report.rows == 330 - 5 - 1 - 19  # each row needs the features of 20 days
