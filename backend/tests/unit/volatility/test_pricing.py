"""Option prices, Greeks and implied volatility, against QuantLib and known tables."""

import json
from math import exp, inf, isnan, nan
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk.volatility.pricing import (
    Terms,
    american_delta,
    american_price,
    at_the_money,
    constant_maturity,
    european_greeks,
    european_price,
    implied_volatility,
    quote_problem,
)

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parents[2] / "fixtures/volatility_reference.json").read_text(encoding="utf-8")
)
OPTIONS = REFERENCE["options"]


def terms(rows: list[dict[str, Any]]) -> tuple[Terms, Any]:
    def column(name: str) -> Any:
        return np.array([row[name] for row in rows], dtype=np.float64)

    return Terms(
        is_call=np.array([row["right"] == "call" for row in rows]),
        spot=column("spot"),
        strike=column("strike"),
        years=column("days") / 365,
        rate=column("rate"),
        dividend_yield=column("dividend_yield"),
    ), column("volatility")


def one(**changes: Any) -> Terms:
    row = {"right": "call", "spot": 100, "strike": 100, "days": 90, "rate": 0.04, "dividend_yield": 0.01}
    return terms([row | {"volatility": 0} | changes])[0]


def column(name: str) -> Any:
    return np.array([row[name] for row in OPTIONS])


def test_european_prices_and_greeks_match_the_reference() -> None:
    found = european_greeks(*terms(OPTIONS))
    np.testing.assert_allclose(european_price(*terms(OPTIONS)), column("european"), rtol=1e-9)
    for name in ("delta", "gamma", "vega", "theta", "rho"):
        np.testing.assert_allclose(getattr(found, name), column(name), rtol=1e-8, atol=1e-12, err_msg=name)


def test_american_prices_and_deltas_match_the_reference() -> None:
    np.testing.assert_allclose(american_price(*terms(OPTIONS)), column("american"), atol=0.012, rtol=0.002)
    np.testing.assert_allclose(american_delta(*terms(OPTIONS)), column("american_delta"), atol=0.006)


def test_american_puts_match_the_table_of_longstaff_and_schwartz() -> None:
    """Their Table 1, column "Finite difference American": strike 40, rate 6%."""
    table = {
        (36, 0.2, 1): 4.478, (36, 0.2, 2): 4.840, (36, 0.4, 1): 7.101, (36, 0.4, 2): 8.508,
        (40, 0.2, 1): 2.314, (40, 0.2, 2): 2.885, (40, 0.4, 1): 5.312, (40, 0.4, 2): 6.920,
        (44, 0.2, 1): 1.110, (44, 0.2, 2): 1.690, (44, 0.4, 1): 3.948, (44, 0.4, 2): 5.647,
    }  # fmt: skip
    rows = [
        {
            "right": "put",
            "spot": s,
            "strike": 40,
            "days": 365 * y,
            "rate": 0.06,
            "dividend_yield": 0,
            "volatility": v,
        }
        for s, v, y in table
    ]
    np.testing.assert_allclose(american_price(*terms(rows)), list(table.values()), atol=0.01)


@settings(max_examples=60, deadline=None)
@given(
    spot=st.floats(5, 500), distance=st.floats(0.6, 1.6), days=st.integers(1, 700),
    rate=st.floats(-0.01, 0.1), dividend=st.floats(0, 0.1), volatility=st.floats(0.05, 1.5),
)  # fmt: skip
def test_parity_greeks_and_order_of_prices_always_hold(
    spot: float, distance: float, days: int, rate: float, dividend: float, volatility: float
) -> None:
    row = {"spot": spot, "strike": spot * distance, "days": days, "rate": rate, "dividend_yield": dividend}
    pair, volatilities = terms([row | {"right": r, "volatility": volatility} for r in ("call", "put")])
    call, put = european_price(pair, volatilities)
    years = days / 365
    forward = spot * exp(-dividend * years) - row["strike"] * exp(-rate * years)
    assert call - put == pytest.approx(forward, abs=1e-8 * spot)  # put-call parity
    greeks, step = european_greeks(pair, volatilities), spot * 1e-4

    def moved(volatility_step: float = 0, **change: float) -> Any:
        fields = {name: getattr(pair, name) + change.get(name, 0) for name in Terms.numbers}
        return european_price(Terms(pair.is_call, **fields), volatilities + volatility_step)

    slope = (moved(spot=step) - moved(spot=-step)) / (2 * step)
    curve = (moved(spot=step) - 2 * moved() + moved(spot=-step)) / step**2
    np.testing.assert_allclose(greeks.delta, slope, atol=1e-4)
    np.testing.assert_allclose(greeks.gamma * spot, curve * spot, atol=1e-2, rtol=1e-2)
    np.testing.assert_allclose(greeks.vega / spot, (moved(1e-5) - moved(-1e-5)) / 2e-5 / spot, atol=1e-5)
    np.testing.assert_allclose(
        greeks.rho / spot, (moved(rate=1e-5) - moved(rate=-1e-5)) / 2e-5 / spot, atol=1e-5
    )
    np.testing.assert_allclose(
        greeks.theta / spot, -(moved(years=1e-6) - moved(years=-1e-6)) / 2e-6 / spot, atol=1e-3, rtol=1e-3
    )
    american = american_price(pair, volatilities)
    worth_now = np.maximum(np.array([1, -1]) * (spot - row["strike"]), 0)
    assert (american >= worth_now - 1e-9 * spot).all()
    assert (american >= np.array([call, put]) - 2e-3 * spot).all()


def test_implied_volatility_returns_to_the_start() -> None:
    contracts, volatility = terms(OPTIONS)
    price = american_price(contracts, volatility)
    found = implied_volatility(contracts, price - 0.01, price + 0.01)
    sure = np.array([not problem for problem in found.problems])
    np.testing.assert_allclose(found.values[sure], volatility[sure], atol=1e-4)
    assert sure.sum() >= 12
    # An option that is worth only its exercise value says nothing about volatility.
    assert isnan(found.values[6])
    assert "exercise" in found.problems[6]


@pytest.mark.parametrize(
    ("bid", "ask", "word"),
    [
        (nan, 5.0, "missing"),
        (5.0, nan, "missing"),
        (5.1, 5.0, "crossed"),
        (0.0, 0.05, "zero"),
        (-1.0, 5.0, "zero"),
        (inf, inf, "missing"),
        (0.5, 9.0, "wide"),
        (120.0, 121.0, "high"),
    ],
)
def test_a_bad_quote_gives_no_value_and_the_reason(bid: float, ask: float, word: str) -> None:
    found = implied_volatility(one(), np.array([bid]), np.array([ask]))
    assert isnan(found.values[0])
    assert word in found.problems[0]


@pytest.mark.parametrize("change", [{"days": 0}, {"days": -1}, {"spot": 0}, {"spot": nan}, {"rate": nan}])
def test_bad_terms_give_no_value(change: dict[str, float]) -> None:
    found = implied_volatility(one(**change), np.array([5.0]), np.array([5.1]))
    assert isnan(found.values[0])
    assert found.problems[0]


def test_a_price_that_hardly_depends_on_volatility_gives_no_value() -> None:
    deep = one(strike=70, days=30)
    found = implied_volatility(deep, np.array([30.1]), np.array([30.7]))
    assert isnan(found.values[0])
    assert "wide" in found.problems[0]
    exact = american_price(deep, np.array([0.6]))
    assert implied_volatility(deep, exact - 0.001, exact + 0.001).values[0] == pytest.approx(0.6, abs=0.001)


def test_one_bad_quote_does_not_change_the_others() -> None:
    contracts, volatility = terms(OPTIONS)
    price = american_price(contracts, volatility)
    bid, ask = price - 0.01, price + 0.01
    before = implied_volatility(contracts, bid, ask).values
    bid[0] = nan
    after = implied_volatility(contracts, bid, ask).values
    assert isnan(after[0])
    np.testing.assert_array_equal(after[1:], before[1:])


def test_an_empty_chain_is_no_problem() -> None:
    empty = np.array([])
    assert implied_volatility(Terms(empty.astype(bool), *[empty] * 5), empty, empty).problems == ()


def test_quote_problem_is_empty_for_a_good_quote() -> None:
    assert quote_problem(5.0, 5.1) == ""


def test_at_the_money_uses_both_sides_of_the_price() -> None:
    strikes = [(95.0, 0.24), (95.0, 0.26), (100.0, 0.20), (105.0, 0.30)]
    assert at_the_money(97.5, strikes) == pytest.approx(0.225)
    assert at_the_money(100, strikes) == pytest.approx(0.20)
    assert at_the_money(106, strikes) is None  # no strike above
    assert at_the_money(100, [(50.0, 0.3), (150.0, 0.3)]) is None  # too far away
    assert at_the_money(100, [(100.0, nan), (95.0, 0.2)]) is None


def test_thirty_days_is_between_two_expiries_in_total_variance() -> None:
    # 0.2^2 x 20 = 0.8 and 0.3^2 x 40 = 3.6; halfway is 2.2, and 2.2 / 30 = 0.07333
    assert constant_maturity({20.0: 0.2, 40.0: 0.3}, 30) == pytest.approx((2.2 / 30) ** 0.5)
    assert constant_maturity({30.0: 0.25, 40.0: 0.3}, 30) == pytest.approx(0.25)
    assert constant_maturity({3.0: 0.9, 20.0: 0.2, 40.0: 0.3, 80.0: 9.0}, 30) == pytest.approx(
        (2.2 / 30) ** 0.5
    )
    for missing in ({20.0: 0.2}, {40.0: 0.2}, {}, {3.0: 0.2, 40.0: 0.2}, {20.0: 0.2, 200.0: 0.2}):
        assert constant_maturity(missing, 30) is None
    assert constant_maturity({20.0: 0.9, 40.0: 0.1}, 30) is None  # variance cannot fall with time
