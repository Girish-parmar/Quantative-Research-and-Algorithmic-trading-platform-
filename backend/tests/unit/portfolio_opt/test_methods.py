"""How the money is divided. Whatever the method finds, the limits are obeyed."""

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk.portfolio_opt.errors import PortfolioPlanError
from quantdesk.portfolio_opt.methods import Array, Limits, Method, covariance, fill, risk_shares, weights

WIDE = Limits(1.0, 1.0)


def table(*moves: float, days: int = 4000, seed: int = 1, shared: float = 0.0) -> Array:
    """Random days with these spreads. `shared` is the correlation of all of them."""
    random = np.random.default_rng(seed)
    one = random.normal(0, 1, (days, 1))
    own = random.normal(0, 1, (days, len(moves)))
    found: Array = (np.sqrt(shared) * one + np.sqrt(1 - shared) * own) * np.array(moves)
    return found


def exact(*moves: float) -> Array:
    """Days with exactly these spreads and no correlation at all."""
    signs = np.array([[1, 1], [1, -1], [-1, 1], [-1, -1]] * 200, dtype=np.float64)
    found: Array = signs * np.array(moves)
    return found


def test_the_limits_by_hand() -> None:
    assert fill(np.array([3.0, 1, 1, 1]), Limits(0.4, 1.0)) == pytest.approx([0.4, 0.2, 0.2, 0.2])
    assert fill(np.array([3.0, 1, 1, 1]), Limits(0.4, 0.6)) == pytest.approx([0.3, 0.1, 0.1, 0.1])
    assert fill(np.array([3.0, 1]), Limits(0.1, 1.0)) == pytest.approx([0.1, 0.1])  # the rest stays cash
    assert fill(np.array([6.0, 3, 1]), Limits(0.4, 1.0)) == pytest.approx([0.4, 0.4, 0.2])


def test_equal_weight() -> None:
    assert weights(Method.EQUAL, table(0.01, 0.05, 0.02), WIDE) == pytest.approx([1 / 3] * 3)


def test_two_that_do_not_move_together() -> None:
    """One moves twice as much as the other. The answers are known from the formulas."""
    line = exact(0.01, 0.02)
    assert weights(Method.INVERSE_VOLATILITY, line, WIDE) == pytest.approx([2 / 3, 1 / 3], abs=1e-3)
    assert weights(Method.RISK_PARITY, line, WIDE) == pytest.approx([2 / 3, 1 / 3], abs=1e-3)
    assert weights(Method.MINIMUM_VARIANCE, line, WIDE) == pytest.approx([0.8, 0.2], abs=1e-3)
    assert weights(Method.HRP, line, WIDE) == pytest.approx([0.8, 0.2], abs=1e-3)


def test_risk_parity_gives_each_the_same_risk() -> None:
    line = table(0.01, 0.02, 0.03, shared=0.4)
    line[:, 2] += 0.5 * line[:, 1]
    found = weights(Method.RISK_PARITY, line, WIDE)
    assert risk_shares(found, covariance(line)) == pytest.approx([1 / 3] * 3, abs=1e-6)
    assert found.sum() == pytest.approx(1)


def test_minimum_variance_is_really_the_smallest() -> None:
    line = table(0.01, 0.015, 0.02, 0.012, shared=0.3)
    limits, spread = Limits(0.4, 1.0), covariance(line)
    found = weights(Method.MINIMUM_VARIANCE, line, limits)
    smallest = found @ spread @ found
    random = np.random.default_rng(2)
    for _ in range(3000):
        other = fill(random.random(4) ** 3, limits)
        assert other @ spread @ other >= smallest * (1 - 1e-9)


def test_hrp_finds_twins_and_treats_a_pair_as_one() -> None:
    """Two pairs, of which the second moves twice as much. So the pairs get 80% and 20%, and share it."""
    one, two = table(0.01, 0.02, seed=3).T
    noise = table(0.0001, 0.0001, seed=4)
    line = np.column_stack((one, two, one + noise[:, 0], two + noise[:, 1]))
    assert weights(Method.HRP, line, WIDE) == pytest.approx([0.4, 0.1, 0.4, 0.1], abs=0.02)
    assert weights(Method.HRP, line[:, [0, 2, 1, 3]], WIDE) == pytest.approx([0.4, 0.4, 0.1, 0.1], abs=0.02)


def test_hrp_puts_twins_beside_each_other_first() -> None:
    """Twins together carry twice the risk of two others, so both pairs get 1/3 and 2/3."""
    one, two, three = table(0.01, 0.01, 0.01, days=40_000, seed=5).T
    line = np.column_stack((one, two, one + table(0.0001, days=40_000, seed=6)[:, 0], three))
    assert weights(Method.HRP, line, WIDE) == pytest.approx([1 / 6, 1 / 3, 1 / 6, 1 / 3], abs=0.01)


def test_few_days_still_give_a_usable_answer() -> None:
    line = table(*[0.01] * 30, days=20)
    spread = covariance(line)
    assert np.linalg.eigvalsh(spread).min() > 0
    assert np.linalg.eigvalsh(np.cov(line.T)).min() < 1e-12
    many = table(0.01, 0.02, days=50_000)
    assert covariance(many) == pytest.approx(np.cov(many.T, bias=True), rel=0.01, abs=1e-6)


@settings(max_examples=60, deadline=None)
@given(
    st.sampled_from(Method), st.integers(2, 12), st.integers(5, 60), st.integers(0, 10**6),
    st.floats(0.01, 1), st.floats(0.05, 1),
)  # fmt: skip
def test_no_method_ever_breaks_a_limit(
    method: Method, count: int, days: int, seed: int, each: float, total: float
) -> None:
    moves = np.random.default_rng(seed).uniform(0.001, 0.08, count)
    line = table(*moves, days=days, seed=seed, shared=0.5)
    found = weights(method, line, Limits(each, total))
    assert np.isfinite(found).all()
    assert found.min() >= 0
    assert found.max() <= each + 1e-9
    assert found.sum() == pytest.approx(min(total, count * each))


def test_what_cannot_be_measured_is_refused() -> None:
    still = np.column_stack((table(0.01)[:, 0], np.zeros(4000)))
    for method in Method:
        if method is not Method.EQUAL:
            with pytest.raises(PortfolioPlanError, match="never moves"):
                weights(method, still, WIDE)
    assert weights(Method.EQUAL, still, WIDE) == pytest.approx([0.5, 0.5])
    for limits in ((0, 1), (1.1, 1), (0.5, 0), (0.5, 1.1)):
        with pytest.raises(PortfolioPlanError):
            Limits(*limits)
