import json
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from cost_samples import FUTURE, INDEX_OPTION, OPTION, SHARE
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.core.domain import Side
from quantdesk.costs.errors import CostError
from quantdesk.costs.service import SCHEDULES, CostService

COSTS = CostService.load()
CHECKED = date(2026, 12, 26)


@pytest.mark.parametrize("broker", ["alpaca", "ibkr"])
def test_every_fee_has_a_source_and_a_check_date(broker: str) -> None:
    fees = COSTS.fees(broker)
    assert len(fees) >= 5
    for fee in fees:
        assert fee.checked == CHECKED
        assert fee.source.startswith("https://") or fee.unverified, fee.id
        starts = [period.start for period in fee.periods]
        assert starts == sorted(set(starts))
        assert bool(starts) != bool(fee.unverified), fee.id


@given(
    quantity=st.decimals("0.01", 100_000, places=2),
    price=st.decimals("0.01", 5000, places=2),
    side=st.sampled_from(Side),
    broker=st.sampled_from(["alpaca", "ibkr"]),
)
def test_costs_are_never_negative_and_grow_with_the_order(
    quantity: D, price: D, side: Side, broker: str
) -> None:
    small = COSTS.total([COSTS.order(broker, SHARE, side, quantity, price, CHECKED)])
    large = COSTS.total([COSTS.order(broker, SHARE, side, 2 * quantity, price, CHECKED)])
    assert 0 <= small <= large


def test_a_guess_is_always_shown() -> None:
    now = COSTS.order("ibkr", SHARE, Side.SELL, D(1), D(10), CHECKED)
    assert now.guessed == ()
    old = COSTS.order("ibkr", SHARE, Side.SELL, D(1), D(10), date(2020, 1, 2))
    assert {"commission", "sec_fee", "taf"} <= set(old.guessed)  # the first known rate is used
    late = COSTS.order("ibkr", SHARE, Side.SELL, D(1), D(10), CHECKED + timedelta(days=93))
    assert "commission" in late.guessed  # it is time to look at the page again
    assert COSTS.margin_interest("ibkr", D(100), CHECKED).guessed  # the page names no number of days


def test_what_is_not_known_is_named_and_not_zero() -> None:
    option = COSTS.order("ibkr", OPTION, Side.BUY, D(1), D(2), CHECKED)
    assert set(option.missing) == {"exchange_fee", "orf"}
    assert COSTS.order("ibkr", FUTURE, Side.BUY, D(1), D(2), CHECKED).missing == ("exchange_fee",)


def test_what_a_broker_does_not_offer_is_refused() -> None:
    with pytest.raises(CostError, match="future"):
        COSTS.order("alpaca", FUTURE, Side.BUY, D(1), D(6000), CHECKED)
    with pytest.raises(CostError, match="SPXW"):
        COSTS.order("alpaca", INDEX_OPTION, Side.BUY, D(1), D(5), CHECKED)
    with pytest.raises(CostError):
        COSTS.order("other", SHARE, Side.BUY, D(1), D(5), CHECKED)
    with pytest.raises(CostError):
        COSTS.order("alpaca", SHARE, Side.BUY, D(0), D(5), CHECKED)


def test_orders_of_two_brokers_have_no_common_total() -> None:
    orders = [COSTS.order(broker, SHARE, Side.BUY, D(1), D(5), CHECKED) for broker in ("alpaca", "ibkr")]
    with pytest.raises(CostError):
        COSTS.total(orders)
    assert COSTS.total([]) == 0


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"source": "https', '"source": "http'),
        ('"rate": "0.0675"', '"rate": 0.0675'),
        ('"checked"', '"chekced"'),
        ('"kinds": ["share", "etf"]', '"kinds": []'),
    ],
)
def test_a_mistake_in_a_schedule_stops_the_start(tmp_path: Path, old: str, new: str) -> None:
    text = (SCHEDULES / "alpaca.json").read_text(encoding="utf-8")
    assert old in text
    (tmp_path / "alpaca.json").write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(CostError, match="alpaca"):
        CostService.load(tmp_path)


def test_the_schedules_hold_no_inexact_numbers() -> None:
    for path in SCHEDULES.glob("*.json"):
        json.loads(path.read_text(encoding="utf-8"), parse_float=pytest.fail)
