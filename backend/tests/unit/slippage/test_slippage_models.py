from dataclasses import replace
from decimal import Decimal as D

import pytest
from cost_samples import OPTION, SHARE
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.core.domain import Side
from quantdesk.core.errors import InputError
from quantdesk.slippage.errors import IlliquidError
from quantdesk.slippage.liquidity import Limits, check_liquidity, liquidity_score
from quantdesk.slippage.models import (
    FixedSlippage,
    Market,
    SlippageModel,
    SpreadSlippage,
    SquareRootImpact,
    expected_price,
)

BUY, SELL = Side.BUY, Side.SELL
MARKET = Market(D("99.90"), D("100.10"), D(10_000), D("0.02"))
LIMITS = Limits(max_share_of_volume=D("0.01"), max_option_spread=D("0.10"))
CENT = D("0.01")


def test_the_square_root_model_by_hand() -> None:
    """Spread 0.002, half is 0.001. Size share 100 / 10,000 = 0.01, its root is 0.1.
    Slippage 0.001 + 1 x 0.02 x 0.1 = 0.003, which is 0.30 at a middle price of 100."""
    assert SquareRootImpact().share(D(100), MARKET) == D("0.003")
    assert expected_price(SquareRootImpact(), BUY, D(100), MARKET, CENT) == D("100.30")
    assert expected_price(SquareRootImpact(), SELL, D(100), MARKET, CENT) == D("99.70")
    assert SquareRootImpact(D(2)).share(D(100), MARKET) == D("0.005")


def test_the_simple_models_by_hand() -> None:
    assert expected_price(SpreadSlippage(), BUY, D(100), MARKET, CENT) == D("100.10")
    assert expected_price(SpreadSlippage(), SELL, D(100), MARKET, CENT) == D("99.90")
    # never better than the quote: 0.0005 is less than half the spread
    assert expected_price(FixedSlippage(D("0.0005")), BUY, D(100), MARKET, CENT) == D("100.10")
    assert expected_price(FixedSlippage(D("0.0025")), BUY, D(100), MARKET, CENT) == D("100.25")


def test_a_price_between_two_ticks_goes_the_bad_way() -> None:
    tick = D("0.05")
    assert expected_price(FixedSlippage(D("0.0021")), BUY, D(1), MARKET, tick) == D("100.25")
    assert expected_price(FixedSlippage(D("0.0021")), SELL, D(1), MARKET, tick) == D("99.75")


numbers = st.decimals("0.01", 1_000_000, places=2)
models = st.one_of(
    st.just(SpreadSlippage()),
    st.builds(FixedSlippage, st.decimals(0, "0.05", places=4)),
    st.builds(SquareRootImpact, st.decimals(0, 5, places=2)),
)


@given(
    model=models,
    bid=st.decimals("0.01", 1000, places=2),
    spread=st.decimals(0, 5, places=2),
    volume=st.decimals(1, 10_000_000, places=0),
    volatility=st.decimals(0, "0.5", places=4),
    sizes=st.lists(numbers, min_size=2, max_size=6),
    tick=st.sampled_from([D("0.01"), D("0.05"), D("0.25")]),
)
def test_a_larger_order_never_gets_a_better_price(
    model: SlippageModel, bid: D, spread: D, volume: D, volatility: D, sizes: list[D], tick: D
) -> None:
    market = Market(bid, bid + spread, volume, volatility)
    buys = [expected_price(model, BUY, size, market, tick) for size in sorted(sizes)]
    sells = [expected_price(model, SELL, size, market, tick) for size in sorted(sizes)]
    assert buys == sorted(buys)
    assert sells == sorted(sells, reverse=True)
    assert buys[0] >= market.ask  # type: ignore[operator]
    assert 0 <= sells[0] <= bid


def test_a_negative_strength_is_refused() -> None:
    """It would give a better price to a larger order."""
    for build in (SquareRootImpact, FixedSlippage):
        with pytest.raises(InputError):
            build(D("-0.1"))


@pytest.mark.parametrize("item", [SHARE, OPTION])
def test_a_liquid_contract_passes(item: object) -> None:
    kind = SHARE.kind if item is SHARE else OPTION.kind
    check_liquidity(kind, BUY, D(100), MARKET, LIMITS)  # exactly 1% of the volume


@pytest.mark.parametrize(
    ("change", "side", "word"),
    [
        ({"bid": D("100.20")}, BUY, "crossed"),
        ({"bid": D(0)}, SELL, "nobody buys"),
        ({"bid": D(0)}, BUY, "nobody buys"),  # it could never be sold again
        ({"bid": None}, SELL, "nobody buys"),
        ({"ask": None}, BUY, "nobody sells"),
        ({"daily_volume": D(9_999)}, BUY, "daily volume"),
        ({"daily_volume": D(0)}, BUY, "daily volume"),
        ({"daily_volume": None}, BUY, "daily volume"),
        ({"daily_volatility": None}, BUY, "volatility"),
        ({"bid": D(90), "ask": D("99.6")}, BUY, "spread"),  # 9.6 / 94.8 = 0.1013
    ],
)
def test_an_illiquid_option_is_refused(change: dict[str, D | None], side: Side, word: str) -> None:
    with pytest.raises(IlliquidError, match=word):
        check_liquidity(OPTION.kind, side, D(100), replace(MARKET, **change), LIMITS)


def test_the_spread_limit_itself_is_allowed() -> None:
    market = replace(MARKET, bid=D(95), ask=D(105))  # 10 / 100
    check_liquidity(OPTION.kind, BUY, D(100), market, LIMITS)
    check_liquidity(SHARE.kind, BUY, D(100), replace(market, ask=D(110)), LIMITS)  # the limit is for options


def test_a_way_out_stays_open_while_there_is_a_buyer() -> None:
    """The limits stop new entries. Closing needs only a real price."""
    thin = replace(MARKET, bid=D(50), daily_volume=D(5))
    check_liquidity(OPTION.kind, SELL, D(100), thin, LIMITS, closing=True)
    with pytest.raises(IlliquidError):
        check_liquidity(OPTION.kind, SELL, D(100), replace(thin, bid=D(0)), LIMITS, closing=True)
    with pytest.raises(IlliquidError):
        check_liquidity(OPTION.kind, BUY, D(100), replace(thin, bid=D(101)), LIMITS, closing=True)
    worthless = replace(thin, bid=D(0), ask=D("0.05"))
    check_liquidity(OPTION.kind, BUY, D(1), worthless, LIMITS, closing=True)  # buying back a short option


def test_the_score_shows_the_room_that_is_left() -> None:
    # share of volume 0.005 of 0.01 leaves 0.5; spread 0.002 of 0.10 leaves 0.98
    assert liquidity_score(OPTION.kind, D(50), MARKET, LIMITS) == D("0.5")
    assert liquidity_score(OPTION.kind, D(100), MARKET, LIMITS) == 0
    assert liquidity_score(OPTION.kind, D(1000), MARKET, LIMITS) == 0
    assert liquidity_score(OPTION.kind, D(1), replace(MARKET, bid=D(0)), LIMITS) == 0
    assert liquidity_score(OPTION.kind, D(1), replace(MARKET, bid=D(96), ask=D(104)), LIMITS) == D("0.2")


def test_a_sale_never_goes_below_zero() -> None:
    """Size share 100, root 10: half the spread 0.5 + 0.5 x 10 is far more than the whole price."""
    cheap = Market(D("0.05"), D("0.15"), D(10), D("0.5"))
    assert expected_price(SquareRootImpact(), SELL, D(1000), cheap, CENT) == 0
