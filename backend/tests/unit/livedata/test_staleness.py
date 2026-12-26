from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest
from live_samples import OPEN, SECOND, SPY

from quantdesk.core.errors import ErrorCode
from quantdesk.livedata.errors import UnusablePriceError
from quantdesk.livedata.models import LivePrice, PriceStatus
from quantdesk.livedata.staleness import judge, require_fresh

AGE = timedelta(seconds=5)
PRICE = LivePrice(SPY, D("600.10"), D("600.12"), D(3), D(4), D("600.11"), OPEN, OPEN, None)


def test_a_price_is_fresh_until_the_limit_and_not_after() -> None:
    assert judge(PRICE, OPEN, AGE, is_open=True) is PriceStatus.FRESH
    assert judge(PRICE, OPEN + AGE, AGE, is_open=True) is PriceStatus.FRESH
    assert judge(PRICE, OPEN + AGE + timedelta(milliseconds=1), AGE, is_open=True) is PriceStatus.STALE


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"bid": D("600.13")}, PriceStatus.BAD),  # crossed
        ({"bid": D(0)}, PriceStatus.BAD),
        ({"bid": None}, PriceStatus.BAD),
        ({"ask": None}, PriceStatus.BAD),
        ({"priced_at": OPEN + 2 * SECOND}, PriceStatus.BAD),  # from the future: a clock is wrong
        ({"gap_since": OPEN}, PriceStatus.GAP),
        ({"priced_at": OPEN - 10 * SECOND}, PriceStatus.STALE),  # new to us, but old at the exchange
    ],
)
def test_other_unusable_prices(change: dict[str, object], status: PriceStatus) -> None:
    assert judge(replace(PRICE, **change), OPEN, AGE, is_open=True) is status  # type: ignore[arg-type]


def test_a_closed_market_and_an_unknown_price_are_never_fresh() -> None:
    assert judge(PRICE, OPEN, AGE, is_open=False) is PriceStatus.CLOSED
    assert judge(None, OPEN, AGE, is_open=True) is PriceStatus.MISSING


@pytest.mark.parametrize("status", list(PriceStatus))
def test_only_a_fresh_price_allows_a_new_entry(status: PriceStatus) -> None:
    if status is PriceStatus.FRESH:
        assert require_fresh(PRICE, status) is PRICE
        return
    with pytest.raises(UnusablePriceError) as error:
        require_fresh(PRICE, status)
    expected = {PriceStatus.GAP: ErrorCode.DATA_GAP, PriceStatus.BAD: ErrorCode.DATA_BAD_PRICE}
    assert error.value.code is expected.get(status, ErrorCode.DATA_STALE)


def test_a_new_price_that_waited_too_long_on_the_way_is_stale() -> None:
    late = replace(PRICE, received_at=OPEN + AGE + SECOND)
    assert judge(late, OPEN + AGE + SECOND, AGE, is_open=True) is PriceStatus.STALE
