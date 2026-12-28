"""Size never exceeds cash, limit or liquidity. Bad inputs give zero size."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.core.domain import Signal
from quantdesk.sizing.errors import SizingError
from quantdesk.sizing.models import (
    CappedKelly,
    FixedAmount,
    FixedQuantity,
    Method,
    PastTrades,
    RiskPerTrade,
    ShareOfEquity,
    SizingSnapshot,
    VolatilityTarget,
)
from quantdesk.sizing.service import SizingService, read_method, write_method

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
SIZING = SizingService()


def signal(value: str = "1", **changes: Any) -> Signal:
    item = Signal(uuid4(), uuid4(), D(value), NOW, NOW + timedelta(hours=1), ())
    return replace(item, **changes)


def snapshot(**changes: Any) -> SizingSnapshot:
    """100,000 of equity, a share of 50, and room for everything."""
    values: dict[str, Any] = {
        "as_of": NOW, "equity": D(100_000), "cash": D(100_000), "price": D(50), "multiplier": D(1),
        "cost_per_unit": D(0), "daily_volume": D(10_000_000), "held_value": D(0), "max_order_value": D(1),
        "max_position": D(1), "max_share_of_volume": D(1), "volatility": D("0.20"), "stop_distance": D(2),
        "past_trades": PastTrades(100, D("0.6"), D("1.5")),
    }  # fmt: skip
    return SizingSnapshot(**(values | changes))


def size(method: Method, item: Signal | None = None, **changes: Any) -> D:
    return SIZING.size(method, item or signal(), snapshot(**changes)).quantity


# ---- each method by hand ----


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        (FixedQuantity(D(30)), 30),
        (FixedAmount(D(1_020)), 20),  # 20.4 shares
        (ShareOfEquity(D("0.10")), 200),
        (VolatilityTarget(D("0.10")), 1_000),  # 100,000 x 0.10 / 0.20 = 50,000
        (RiskPerTrade(D("0.01")), 500),  # 1,000 at risk, 2 for each share
        (CappedKelly(D("0.25"), D("0.50")), 166),  # (0.6 - 0.4 / 1.5) x 0.25 = 8.33%
        (CappedKelly(D("0.50"), D("0.05")), 100),  # 16.7%, but at most 5%
    ],
)
def test_each_method_by_hand(method: Method, expected: int) -> None:
    assert size(method) == expected


def test_a_weaker_signal_gives_a_smaller_size_and_a_short_one_the_same() -> None:
    assert size(ShareOfEquity(D("0.10")), signal("0.5")) == 100
    assert size(ShareOfEquity(D("0.10")), signal("-0.5")) == 100
    assert size(ShareOfEquity(D("0.10")), signal("0")) == 0


def test_a_contract_counts_with_its_multiplier() -> None:
    assert size(FixedAmount(D(10_000)), multiplier=D(100)) == 2
    assert size(RiskPerTrade(D("0.01")), multiplier=D(100)) == 5


# ---- the limits ----


@pytest.mark.parametrize(
    ("changes", "expected", "word"),
    [
        ({"cash": D(1_000)}, 20, "cash"),
        ({"cash": D(1_000), "cost_per_unit": D(1)}, 19, "cash"),
        ({"max_order_value": D("0.05")}, 100, "order"),
        ({"max_position": D("0.10")}, 200, "position"),
        ({"max_position": D("0.10"), "held_value": D(6_000)}, 80, "position"),
        ({"max_position": D("0.10"), "held_value": D(20_000)}, 0, "position"),
        ({"max_share_of_volume": D("0.01"), "daily_volume": D(1_000)}, 10, "volume"),
        ({}, 1_000, ""),
    ],
)
def test_the_smallest_limit_wins(changes: dict[str, Any], expected: int, word: str) -> None:
    found = SIZING.size(FixedQuantity(D(1_000)), signal(), snapshot(**changes))
    assert (found.quantity, found.wanted) == (D(expected), D(1_000))
    assert word in found.reason
    assert bool(found.reason) == (expected != 1_000)


AMOUNT = st.decimals(min_value=0, max_value=10**7, places=2)
SHARE = st.decimals(min_value=0, max_value=1, places=4)
METHODS = st.sampled_from(
    [
        FixedQuantity(D(10**9)), FixedAmount(D(10**12)), ShareOfEquity(D(1)), VolatilityTarget(D("0.5")),
        RiskPerTrade(D("0.05")), CappedKelly(D("0.5"), D("0.5")),
    ]
)  # fmt: skip


@given(
    METHODS, AMOUNT, AMOUNT, st.decimals(min_value=D("0.0001"), max_value=10**5, places=4),
    st.sampled_from([D(1), D(50), D(100)]), AMOUNT, AMOUNT, SHARE, SHARE, SHARE,
    st.decimals(min_value=0, max_value=5, places=3), st.decimals(min_value=-1, max_value=1, places=2),
)  # fmt: skip
def test_no_case_exceeds_cash_limit_or_liquidity(
    method: Method, equity: D, cash: D, price: D, multiplier: D, volume: D, held: D,
    order: D, position: D, share: D, cost: D, strength: D,
) -> None:  # fmt: skip
    item = snapshot(
        equity=equity, cash=cash, price=price, multiplier=multiplier, daily_volume=volume, held_value=held,
        max_order_value=order, max_position=position, max_share_of_volume=share, cost_per_unit=cost,
    )  # fmt: skip
    found = SIZING.size(method, signal(str(strength)), item)
    quantity, value = found.quantity, found.quantity * price * multiplier
    assert quantity >= 0
    assert quantity == quantity.to_integral_value()
    assert value + quantity * cost <= cash
    assert value <= order * equity
    if quantity:
        assert held + value <= position * equity
    assert quantity <= share * volume
    assert quantity <= found.wanted


# ---- bad inputs ----

BAD = [None, D(0), D(-1), D("NaN"), D("Infinity"), 1.5, "100", True]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("name", ["equity", "cash", "price", "multiplier", "daily_volume"])
def test_bad_numbers_give_zero_size(name: str, bad: object) -> None:
    found = SIZING.size(FixedQuantity(D(10)), signal(), snapshot(**{name: bad}))
    assert (found.quantity, found.wanted) == (D(0), D(0))
    assert found.reason


@pytest.mark.parametrize("bad", [value for value in BAD if value != D(0) or value is None])
@pytest.mark.parametrize(
    "name", ["held_value", "cost_per_unit", "max_order_value", "max_position", "max_share_of_volume"]
)
def test_a_bad_limit_gives_zero_size(name: str, bad: object) -> None:
    assert SIZING.size(FixedQuantity(D(10)), signal(), snapshot(**{name: bad})).quantity == 0


@pytest.mark.parametrize("bad", BAD)
def test_a_method_without_its_number_gives_zero_size(bad: object) -> None:
    assert size(VolatilityTarget(D("0.10")), volatility=bad) == 0
    assert size(RiskPerTrade(D("0.01")), stop_distance=bad) == 0
    assert size(FixedQuantity(D(5)), volatility=bad, stop_distance=bad, past_trades=None) == 5


@pytest.mark.parametrize(
    "past",
    [
        None,
        PastTrades(29, D("0.6"), D("1.5")),  # too few to know
        PastTrades(100, D("0.4"), D("1.5")),  # no edge
        PastTrades(100, D("0.3"), D("1.5")),  # a loss on average
        PastTrades(100, D("1.1"), D("1.5")),
        PastTrades(100, D("0.6"), D(0)),
        PastTrades(100, D("NaN"), D(1)),
    ],
)
def test_kelly_without_a_known_edge_gives_zero_size(past: PastTrades | None) -> None:
    found = SIZING.size(CappedKelly(D("0.25"), D("0.2")), signal(), snapshot(past_trades=past))
    assert found.quantity == 0
    assert found.reason


def test_an_old_or_early_signal_gives_zero_size() -> None:
    late = signal(known_at=NOW - timedelta(hours=2), expires_at=NOW)
    early = signal(known_at=NOW + timedelta(seconds=1))
    assert size(FixedQuantity(D(5)), late) == 0
    assert size(FixedQuantity(D(5)), early) == 0


# ---- the saved format ----


@pytest.mark.parametrize(
    ("data", "method"),
    [
        ({"method": "volatility_target", "target": "0.10"}, VolatilityTarget(D("0.10"))),
        ({"method": "fixed_quantity", "quantity": 5}, FixedQuantity(D(5))),
        ({"method": "fixed_amount", "amount": 1000}, FixedAmount(D(1000))),
        ({"method": "share_of_equity", "share": "0.1"}, ShareOfEquity(D("0.1"))),
        ({"method": "risk_per_trade", "risk": "0.01"}, RiskPerTrade(D("0.01"))),
        ({"method": "capped_kelly", "fraction": "0.25", "cap": "0.1"}, CappedKelly(D("0.25"), D("0.1"))),
    ],
)
def test_a_method_is_read_and_written(data: dict[str, object], method: Method) -> None:
    assert read_method(data) == method
    assert read_method(write_method(method)) == method


@pytest.mark.parametrize(
    "data",
    [
        {}, {"method": "all_in"}, {"method": "fixed_quantity"}, {"method": "fixed_quantity", "quantity": 0},
        {"method": "fixed_quantity", "quantity": "1.5"}, {"method": "fixed_quantity", "quantity": 0.1},
        {"method": "fixed_quantity", "quantity": 1, "x": 2}, {"method": "volatility_target", "target": "0.6"},
        {"method": "share_of_equity", "share": "1.1"}, {"method": "risk_per_trade", "risk": "0.06"},
        {"method": "capped_kelly", "fraction": "0.6", "cap": "0.1"},
        {"method": "capped_kelly", "fraction": "0.5", "cap": "NaN"}, {"method": ["x"]},
    ],
)  # fmt: skip
def test_a_bad_method_is_refused(data: dict[str, object]) -> None:
    with pytest.raises(SizingError):
        read_method(data)
