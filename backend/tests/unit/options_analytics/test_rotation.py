"""Section 9 of the analytics specification."""

import numpy as np
import pytest

from quantdesk.options_analytics.rotation import (
    HOLD_DAYS,
    NEEDED_DAYS,
    Zone,
    against_benchmark,
    is_candidate,
    rotate,
    zone_of,
)


def path(count: int, seed: int) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
    return np.asarray(100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, 0.01, count))))


@pytest.mark.parametrize(
    ("ratio", "momentum", "zone"),
    [
        (101, 101, Zone.LEADING),
        (101, 100, Zone.WEAKENING),
        (100, 100, Zone.LAGGING),
        (100, 101, Zone.IMPROVING),
        (float("nan"), 101, None),
        (101, float("nan"), None),
    ],
)
def test_the_zones(ratio: float, momentum: float, zone: Zone | None) -> None:
    assert zone_of(ratio, momentum) == zone


def test_the_formula_step_by_step() -> None:
    """The same steps, written as slowly as the specification says them."""
    asset, benchmark = path(700, 1), path(700, 2)
    ratio, momentum = rotate(asset, benchmark)
    strength = asset / benchmark

    def ratio_at(t: int) -> float:
        share = [strength[i] / np.mean(strength[i - 49 : i + 1]) for i in range(t - 251, t + 1)]
        return float(100 + (share[-1] - np.mean(share)) / np.std(share, ddof=1))

    assert ratio[699] == pytest.approx(ratio_at(699))
    ratios = {t: ratio_at(t) for t in range(699 - 251 - 10, 700)}
    changes = [ratios[t] - ratios[t - 10] for t in range(699 - 251, 700)]
    assert momentum[699] == pytest.approx(100 + (changes[-1] - np.mean(changes)) / np.std(changes, ddof=1))


def test_the_first_value_and_no_look_ahead() -> None:
    asset, benchmark = path(700, 1), path(700, 2)
    ratio, momentum = rotate(asset, benchmark)
    assert np.isnan(ratio[49 + 250])
    assert np.isfinite(ratio[49 + 251])
    assert np.isnan(momentum[NEEDED_DAYS - 2])
    assert np.isfinite(momentum[NEEDED_DAYS - 1])
    changed = asset.copy()
    changed[650:] *= 3
    again = rotate(changed, benchmark)
    np.testing.assert_array_equal(ratio[:650], again[0][:650])
    np.testing.assert_array_equal(momentum[:650], again[1][:650])


def test_too_short_or_without_movement_gives_no_zone() -> None:
    ratio, momentum = rotate(path(40, 1), path(40, 2))
    assert np.isnan(ratio).all()
    assert np.isnan(momentum).all()
    flat = np.full(700, 5.0)
    assert np.isnan(rotate(flat, flat)[0]).all()


LAG, IMP, WEAK = Zone.LAGGING, Zone.IMPROVING, Zone.WEAKENING


@pytest.mark.parametrize(
    ("zones", "expected"),
    [
        ([LAG, IMP, IMP, IMP], True),
        ([LAG, LAG, IMP, IMP, IMP], True),
        ([LAG, IMP, IMP], False),
        ([LAG, IMP, IMP, IMP, IMP], False),  # the signal comes once, on the third close
        ([WEAK, IMP, IMP, IMP], False),  # it did not come from lagging
        ([LAG, IMP, LAG, IMP, IMP], False),
        ([None, IMP, IMP, IMP], False),
        ([IMP, IMP, IMP], False),
        ([], False),
    ],
)
def test_buy_at_low_needs_three_closes(zones: list[Zone | None], expected: bool) -> None:
    assert is_candidate(zones) is expected


def test_past_cases_are_compared_with_holding_the_benchmark() -> None:
    """Bought at the close after the signal and held for 20 days. By hand: 10% against 5%."""
    zones: list[Zone | None] = [LAG, IMP, IMP, IMP, *[IMP] * 40]
    asset, benchmark = np.full(44, 100.0), np.full(44, 100.0)
    asset[4 + HOLD_DAYS :], benchmark[4 + HOLD_DAYS :] = 110, 105
    asset[3] = 1  # the close of the signal itself must not be the buying price
    found = against_benchmark(zones, asset, benchmark)
    assert found.asset.count == 1
    assert found.asset.average == pytest.approx(0.10)
    assert found.benchmark.average == pytest.approx(0.05)
    assert found.difference.average == pytest.approx(0.05)


def test_unfinished_and_overlapping_cases_are_left_out() -> None:
    zones: list[Zone | None] = [LAG, IMP, IMP, IMP, LAG, IMP, IMP, IMP, *[IMP] * 30]
    prices = np.full(len(zones), 100.0)
    assert against_benchmark(zones, prices, prices).asset.count == 1
    assert against_benchmark(zones[:20], prices[:20], prices[:20]).asset.count == 0


def test_the_days_needed_are_what_the_formula_uses() -> None:
    assert NEEDED_DAYS == 50 + 251 + 10 + 251
