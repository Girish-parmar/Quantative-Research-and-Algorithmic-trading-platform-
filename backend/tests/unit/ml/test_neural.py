"""Small networks. They look at the days before, and stop learning before they learn noise."""

import subprocess
import sys
from dataclasses import replace

import numpy as np
import pytest

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import NETWORKS, Array, Method, Samples
from quantdesk.ml.neural import chances, hold_back, learn


def samples(days: int = 1500, lag: int = 0, seed: int = 1, *, noise: float = 0.5) -> Samples:
    """The answer depends on the first feature, `lag` days before. The second feature means nothing."""
    random = np.random.default_rng(seed)
    line = random.normal(0, 1, (days + 9, 2)) * np.array([0.01, 100.0])
    x = np.stack([line[day : day + 10] for day in range(days)])
    y = (x[:, -1 - lag, 0] * 100 + random.normal(0, noise, days) > 0).astype(np.float64)
    begins = np.arange(days, dtype=np.float64)
    return Samples(x, y, begins, begins + 1, np.zeros(days, dtype=np.intp))


def right(method: Method, one: Samples, other: Samples) -> float:
    found = chances(method, learn(method, one, seed=1), other.x)
    return float(((found > 0.5) == (other.y == 1)).mean())


@pytest.mark.parametrize("method", sorted(NETWORKS))
def test_a_pattern_is_found_and_the_same_seed_repeats(method: Method) -> None:
    one, other = samples(), samples(seed=2)
    first, second, third = (learn(method, one, seed=seed) for seed in (1, 1, 2))
    assert all(type(value) is np.ndarray and value.dtype == np.float64 for value in first.values())
    assert first.keys() == second.keys()
    assert all((first[name] == second[name]).all() for name in first)
    assert any((first[name] != third[name]).any() for name in first)
    found = chances(method, first, other.x)
    assert ((found > 0.5) == (other.y == 1)).mean() > 0.75
    assert ((found > 0) & (found < 1)).all()


def test_two_of_them_see_the_days_before() -> None:
    one, other = samples(lag=3), samples(lag=3, seed=2)
    assert right(Method.LSTM, one, other) > 0.7
    assert right(Method.TRANSFORMER, one, other) > 0.7
    assert right(Method.FORWARD, one, other) < 0.56  # it sees only the last day


@pytest.mark.parametrize("method", sorted(NETWORKS))
def test_noise_teaches_almost_nothing(method: Method) -> None:
    one, other = samples(noise=1e6), samples(seed=2, noise=1e6)
    found = chances(method, learn(method, one, seed=1), other.x)
    loss = -np.log(np.where(other.y == 1, found, 1 - found)).mean()
    assert loss < np.log(2) + 0.01


def test_what_later_days_do_not_confirm_is_forgotten() -> None:
    """The pattern turns around in the last fifth. So nothing helped, and the dummy is what stays."""
    one = samples(500, noise=0.1)
    turned = np.where(np.arange(500) < 400, one.y, 1 - one.y)
    kept = learn(Method.FORWARD, replace(one, y=turned), seed=1)
    assert chances(Method.FORWARD, kept, one.x) == pytest.approx([turned[:399].mean()] * 500, abs=1e-6)


def test_one_answer_teaches_nothing() -> None:
    one = samples(300)
    with pytest.raises(ModelInputError, match="same answer"):
        learn(Method.FORWARD, replace(one, y=np.ones(300)), seed=1)


def test_the_days_that_decide_when_to_stop_are_not_learned() -> None:
    begins = np.repeat(np.arange(100, dtype=np.float64), 2)
    ends = begins + np.tile([1.0, 7.0], 100)
    learned, checked = hold_back(begins, ends)
    assert begins[checked].min() == 80
    assert ends[learned].max() < 80
    assert len(checked) == 40
    assert len(learned) == 79 + 73  # an answer that is known on day 80 itself is too late


@pytest.mark.parametrize("method", sorted(NETWORKS))
def test_each_row_is_answered_alone(method: Method) -> None:
    """An answer must not depend on the rows beside it, because in trading there is only one."""
    one = samples(400)
    kept = learn(method, one, seed=1)
    together: Array = chances(method, kept, one.x[:50])
    alone = np.concatenate([chances(method, kept, one.x[place : place + 1]) for place in range(50)])
    assert together == pytest.approx(alone, abs=1e-6)


def test_other_processes_do_not_load_the_large_libraries() -> None:
    code = "import sys, quantdesk.apps.trader; print({'torch', 'sklearn'} & set(sys.modules))"
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert found.stdout.strip() == "set()"
