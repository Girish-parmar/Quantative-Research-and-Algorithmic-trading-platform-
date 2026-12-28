"""Costs worked out by hand from the brokers' own price pages. The sums are written beside each order."""

from datetime import date
from decimal import Decimal as D

import pytest
from cost_samples import FUTURE, OPTION, SHARE

from quantdesk.core.domain import Side
from quantdesk.costs.service import CostService
from quantdesk.instruments.models import Instrument

BUY, SELL = Side.BUY, Side.SELL
NOW = date(2026, 12, 28)
"""SEC 0.0000206 of the value of a sale. TAF is free until the end of 2026. CAT 0.000003 per share."""
NEXT_YEAR = date(2027, 1, 4)
"""TAF again: 0.000195 per share sold, at most 9.79, and 0.00329 per contract sold."""


@pytest.fixture(scope="module")
def costs() -> CostService:
    return CostService.load()


@pytest.mark.parametrize(
    ("item", "side", "quantity", "price", "day", "total"),
    [
        # CAT 100 x 0.000003 = 0.0003, up to 0.01
        (SHARE, BUY, "100", "470.25", NOW, "0.01"),
        # SEC 47,025 x 0.0000206 = 0.968715, up to 0.97. CAT 0.01
        (SHARE, SELL, "100", "470.25", NOW, "0.98"),
        # the same, and TAF 100 x 0.000195 = 0.0195, up to 0.02
        (SHARE, SELL, "100", "470.25", NEXT_YEAR, "1.00"),
        # SEC 1,000,000 x 0.0000206 = 20.60. TAF 19.50, at most 9.79. CAT 0.30
        (SHARE, SELL, "100000", "10", NEXT_YEAR, "30.69"),
        # January 2026: SEC 0. TAF 0.0195, up to 0.02. CAT 0.01
        (SHARE, SELL, "100", "470.25", date(2026, 1, 15), "0.03"),
        # May 2025: SEC 47,025 x 0.0000278 = 1.307295, up to 1.31. TAF 0.0166, up to 0.02. CAT 0.01
        (SHARE, SELL, "100", "470.25", date(2025, 5, 13), "1.34"),
        # one day later the SEC fee was 0
        (SHARE, SELL, "100", "470.25", date(2025, 5, 14), "0.03"),
        # SEC 2,500 x 0.0000206 = 0.0515, up to 0.06. CAT 1,000 x 0.000003 = 0.003, up to 0.01.
        # ORF 10 x 0.015 = 0.15. OCC 10 x 0.025 = 0.25
        (OPTION, SELL, "10", "2.50", NOW, "0.47"),
        # the same, and TAF 10 x 0.00329 = 0.0329, up to 0.04
        (OPTION, SELL, "10", "2.50", NEXT_YEAR, "0.51"),
        # CAT 300,000 x 0.000003 = 0.90. ORF 45.00. OCC for at most 2,750 contracts = 68.75
        (OPTION, BUY, "3000", "1", NOW, "114.65"),
        # CAT 0.01, ORF 0.015 up to 0.02, OCC 0.025 up to 0.03
        (OPTION, BUY, "1", "2.50", NOW, "0.06"),
    ],
)
def test_alpaca_orders(
    costs: CostService, item: Instrument, side: Side, quantity: str, price: str, day: date, total: str
) -> None:
    order = costs.order("alpaca", item, side, D(quantity), D(price), day)
    assert costs.total([order]) == D(total)
    assert order.missing == ()


def test_alpaca_rounds_each_fee_once_a_day(costs: CostService) -> None:
    """SEC 3 x 0.968715 = 2.906145, up to 2.91. CAT 0.0009, up to 0.01. Not three times 0.98."""
    orders = [costs.order("alpaca", SHARE, SELL, D(100), D("470.25"), NOW)] * 3
    assert costs.total(orders) == D("2.92")


@pytest.mark.parametrize(
    ("item", "side", "quantity", "price", "day", "total"),
    [
        # the examples on the broker's page; CAT is far below a cent in each of them
        (SHARE, BUY, "100", "25", NOW, "1.00"),
        (SHARE, BUY, "1000", "25", NOW, "5.00"),
        (SHARE, BUY, "1000", "0.25", NOW, "2.50"),
        (SHARE, BUY, "10", "0.20", NOW, "0.02"),
        (SHARE, BUY, "0.5", "10", NOW, "0.05"),
        (SHARE, BUY, "0.05", "15", NOW, "0.01"),
        (OPTION, BUY, "1", "2", NOW, "1.00"),
        (OPTION, BUY, "2", "5", NOW, "1.30"),
        (OPTION, BUY, "3", "0.075", NOW, "1.50"),
        (OPTION, BUY, "5", "0.03", NOW, "1.25"),
        # 1% of 0.15 is 0.0015, but never less than 0.01
        (SHARE, BUY, "0.01", "15", NOW, "0.01"),
        # a price on the border has the higher rate: 10 x 0.50 and 10 x 0.65
        (OPTION, BUY, "10", "0.05", NOW, "5.00"),
        (OPTION, BUY, "10", "0.10", NOW, "6.50"),
        # 200 x 0.005 = 1.00. SEC 10,000 x 0.0000206 = 0.206. CAT 0.0006. Together 1.2066
        (SHARE, SELL, "200", "50", NOW, "1.21"),
        # 10.00. SEC 2.06. TAF 2,000 x 0.000195 = 0.39. CAT 0.006. Together 12.456
        (SHARE, SELL, "2000", "50", NEXT_YEAR, "12.46"),
        # 10 x 0.65 = 6.50. SEC 2,500 x 0.0000206 = 0.0515. CAT 10 x 0.0003 = 0.003. Together 6.5545
        (OPTION, SELL, "10", "2.50", NOW, "6.55"),
        # 3 x 0.85, without the exchange's own fee, which is reported as missing
        (FUTURE, BUY, "3", "6000", NOW, "2.55"),
    ],
)
def test_interactive_brokers_orders(
    costs: CostService, item: Instrument, side: Side, quantity: str, price: str, day: date, total: str
) -> None:
    order = costs.order("ibkr", item, side, D(quantity), D(price), day)
    assert costs.total([order]) == D(total)
    assert bool(order.missing) == (item is not SHARE)


@pytest.mark.parametrize(
    ("broker", "loan", "days", "interest"),
    [
        ("alpaca", "5000", 1, "0.94"),  # the example on their page: 5,000 x 0.0675 / 360
        ("alpaca", "5000", 3, "2.81"),  # a Friday counts three days: 2.8125
        # 100,000 x 0.0564 / 360 = 15.6667 and 50,000 x 0.0514 / 360 = 7.1389
        ("ibkr", "150000", 1, "22.81"),
        ("ibkr", "0", 1, "0.00"),
    ],
)
def test_interest_on_borrowed_money(
    costs: CostService, broker: str, loan: str, days: int, interest: str
) -> None:
    assert costs.margin_interest(broker, D(loan), NOW, days=days).amount == D(interest)


def test_borrowed_shares(costs: CostService) -> None:
    # 150 shares count as 200: 200 x 20 x 0.30 / 360 = 3.3333
    assert costs.borrow_fee("alpaca", D(150), D(20), D("0.30"), NOW).amount == D("3.33")
    # 150 x 20 x 0.30 / 360 = 2.50
    assert costs.borrow_fee("ibkr", D(150), D(20), D("0.30"), NOW).amount == D("2.50")
