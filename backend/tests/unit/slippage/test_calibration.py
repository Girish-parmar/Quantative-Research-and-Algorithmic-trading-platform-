import random
from decimal import Decimal as D

import pytest

from quantdesk.core.domain import Side
from quantdesk.slippage.calibration import MIN_FILLS, Observation, fit
from quantdesk.slippage.models import Market, SquareRootImpact


def observations(k: str, count: int, noise: str = "0") -> list[Observation]:
    """Fills that follow the model exactly, or nearly."""
    source = random.Random(7)  # noqa: S311 - repeatable on purpose
    result = []
    for number in range(count):
        middle = D(50 + number % 40)
        market = Market(middle - D("0.05"), middle + D("0.05"), D(100_000), D("0.02"))
        quantity = D(source.randint(10, 1000))
        side = Side.BUY if number % 2 else Side.SELL
        share = SquareRootImpact(D(k)).share(quantity, market) + D(source.randint(-100, 100)) / 100 * D(noise)
        price = middle * (1 + share if side is Side.BUY else 1 - share)
        result.append(Observation(side, quantity, price, market))
    return result


@pytest.mark.parametrize("k", ["0", "0.5", "1", "2.5"])
def test_a_known_strength_is_found(k: str) -> None:
    found = fit(observations(k, MIN_FILLS))
    assert found is not None
    assert found.k == pytest.approx(D(k), abs=D("1e-12"))
    assert found.fills == MIN_FILLS


def test_noise_does_not_move_it_far() -> None:
    found = fit(observations("1.5", 1000, noise="0.0005"))
    assert found is not None
    assert abs(found.k - D("1.5")) < D("0.1")


def test_too_few_fills_give_no_value() -> None:
    assert MIN_FILLS == 100
    assert fit(observations("1", MIN_FILLS - 1)) is None


def test_lucky_fills_never_give_a_negative_strength() -> None:
    lucky = observations("0", MIN_FILLS, noise="0")
    better = [
        Observation(o.side, o.quantity, o.market.middle, o.market)
        for o in lucky  # all at the middle price
    ]
    found = fit(better)
    assert found is not None
    assert found.k == 0
    assert found.real_against_expected == 0


def test_the_report_compares_real_with_expected() -> None:
    """Expected with the starting strength of 1. The goal in T104 is at most 1.5."""
    same = fit(observations("1", MIN_FILLS))
    worse = fit(observations("3", MIN_FILLS))
    assert same is not None
    assert worse is not None
    assert same.real_against_expected == pytest.approx(D(1), abs=D("1e-9"))
    assert worse.real_against_expected > D("1.1")
