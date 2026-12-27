"""How likely a result is only luck. The known answers are from the papers or worked out by hand."""

from math import sqrt
from statistics import NormalDist

import numpy as np
import pytest

from quantdesk.validation.errors import ValidationError
from quantdesk.validation.statistics import (
    best_of_luck,
    deflated,
    outcomes,
    overfitting,
    probability_above,
    sharpe,
    sureness,
    table_of,
)


def steady(count: int, seed: int, mean: float = 0.0, move: float = 0.01) -> list[float]:
    """Random days with exactly this average and spread."""
    line = np.random.default_rng(seed).normal(0, 1, count)
    line = (line - line.mean()) / line.std(ddof=1)
    return [float(value) for value in mean + move * line]


def test_the_example_of_the_paper() -> None:
    """Bailey and Lopez de Prado (2014): 100 trials, 5 years of days, a yearly Sharpe ratio of 2.5."""
    luck = best_of_luck(100, 0.5 / 250)
    assert luck == pytest.approx(0.1132, abs=1e-4)
    found = sureness(2.5 / sqrt(250), luck, 1250, -3, 10)
    assert found == pytest.approx(0.9004, abs=1e-4)


def test_sureness_by_hand() -> None:
    """26 normal days: 0.2 times the root of 25, over the root of 1.02."""
    assert sureness(0.2, 0, 26, 0, 3) == pytest.approx(NormalDist().cdf(1 / sqrt(1.02)))


def test_the_sharpe_ratio_by_hand() -> None:
    assert sharpe([0.01, 0.03]) == pytest.approx(0.02 / (0.01 * sqrt(2)))
    assert sharpe([0.01]) == sharpe([0.01, 0.01]) == 0


def test_a_single_trial_needs_no_discount_and_none_is_impossible() -> None:
    assert best_of_luck(1, 0.5) == 0
    assert best_of_luck(2, 1) < best_of_luck(10, 1) < best_of_luck(1000, 1)
    with pytest.raises(ValidationError):
        best_of_luck(0, 1)
    with pytest.raises(ValidationError):
        best_of_luck(5, -1)


def test_normal_days_give_the_usual_sureness() -> None:
    line = steady(401, 1, mean=0.001)  # 0.1 for one day, times the root of 400, is two standard errors
    found = probability_above(line, 0)
    assert found == pytest.approx(0.977, abs=0.004)
    assert probability_above(line, sharpe(line)) == pytest.approx(0.5)


def test_too_little_is_not_known() -> None:
    assert probability_above([0.01] * 100, 0) is None
    assert probability_above(steady(29, 1), 0) is None
    assert deflated(steady(29, 1), 1, []) is None
    assert sureness(3, 0, 100, 5, 1) is None  # such days do not exist


def test_every_attempt_makes_the_same_result_weaker() -> None:
    line = steady(500, 2, mean=0.0015)
    found = [deflated(line, count, [0.0, 0.1]) or 0 for count in (2, 10, 100, 1000)]
    assert found == sorted(found, reverse=True)
    assert len(set(found)) == 4


def test_trials_that_are_alike_do_not_hide_their_number() -> None:
    line = steady(500, 2, mean=0.0015)
    alike = deflated(line, 100, [0.1, 0.1, 0.1])
    assert alike == deflated(line, 100, []) == probability_above(line, best_of_luck(100, 1 / 499))
    wide = deflated(line, 100, [-0.3, 0.3])
    assert wide is not None and alike is not None and wide < alike


def test_more_results_than_attempts_is_a_mistake() -> None:
    with pytest.raises(ValidationError):
        deflated(steady(100, 1), 1, [0.1, 0.2])


# ---- overfitting ----


def table(*columns: list[float]) -> np.ndarray[tuple[int, ...], np.dtype[np.float64]]:
    return np.array(columns).T


def test_overfitting_by_hand() -> None:
    good, bad = [0.02, 0.01, 0.02, 0.01, 0.02], [-0.02, -0.01, -0.02, -0.01, -0.02]
    switched = overfitting(table(good + bad, bad + good), blocks=2)
    assert switched is not None
    assert (switched.probability, switched.by_rank, switched.trials) == (1, 1, 2)
    lasting = overfitting(table(good + good, bad + bad), blocks=2)
    assert lasting is not None
    assert (lasting.probability, lasting.by_rank) == (0, 0)


def test_equally_good_settings_are_no_overfitting() -> None:
    more, less = [0.03, 0.01, 0.03, 0.01, 0.03], [0.02, 0.01, 0.02, 0.0, 0.02]
    found = overfitting(table(more + less, less + more), blocks=2)
    assert found is not None
    assert found.by_rank == 1  # the other one was better afterwards
    assert found.probability == 0  # but this one earned as well


def test_the_best_of_many_random_ones_is_often_only_luck() -> None:
    random = np.random.default_rng(5).normal(0, 0.01, (600, 40))
    found = overfitting(random)
    assert found is not None
    assert found.probability > 0.2
    random[:, 7] += 0.004
    better = overfitting(random)
    assert better is not None
    assert better.probability == 0


def test_too_few_days_or_trials_say_nothing() -> None:
    assert overfitting(np.zeros((59, 5))) is None
    assert overfitting(np.zeros((600, 1))) is None
    flat = overfitting(np.zeros((600, 3)))
    assert flat is not None
    assert flat.probability == 1  # all are equal, and none earns


def test_only_trials_that_know_every_day_are_compared() -> None:
    found = table_of([{1: 0.1, 2: 0.2}, {1: 0.3}, {1: 0.5, 2: 0.6, 3: 0.7}], [1, 2])
    assert found.tolist() == [[0.1, 0.5], [0.2, 0.6]]
    assert table_of([], [1, 2]).shape == (2, 0)


# ---- a range of outcomes ----


def test_the_same_days_in_another_order_give_a_range() -> None:
    line = steady(250, 3, mean=0.0005)
    found = outcomes(line)
    assert found is not None
    total = float(np.prod(1 + np.array(line)) - 1)
    assert found.total_return.low < total < found.total_return.high
    assert found.total_return.low < found.total_return.middle < found.total_return.high
    assert found.sharpe.low < sharpe(line) < found.sharpe.high
    assert 0 < found.largest_fall.low < found.largest_fall.high < 1
    assert 0.05 < found.loses < 0.5
    assert outcomes(line) == found
    assert outcomes(line, seed=1) != found


def test_a_range_by_hand() -> None:
    found = outcomes([0.01] * 40)
    assert found is not None
    growth = 1.01**40 - 1
    assert found.total_return.low == pytest.approx(growth)
    assert found.total_return.high == pytest.approx(growth)
    assert (found.largest_fall.high, found.loses, found.sharpe.middle) == (0, 0, 0)
    falling = outcomes([-0.01] * 40)
    assert falling is not None
    assert falling.largest_fall.low == pytest.approx(1 - 0.99**40)
    assert falling.loses == 1
    assert outcomes([0.01] * 29) is None


def test_days_that_follow_each_other_stay_together() -> None:
    """Ten good days and ten bad ones in turn fall further than single days in any order."""
    line = ([0.01] * 10 + [-0.01] * 10) * 15
    mixed = [0.01, -0.01] * 150
    one, two = outcomes(line), outcomes(mixed)
    assert one is not None and two is not None
    assert one.largest_fall.middle > 2 * two.largest_fall.middle
