"""The world in which an agent trades. Its money must be the money of the real ledger."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from ledger_samples import ACME

from quantdesk.apps.wiring import SHARE_FEES, share_fee
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Fill, Mode, Side
from quantdesk.costs.service import CostService
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.rl_env import Deal, Track, TradingEnv, play
from quantdesk.portfolio import ledger
from quantdesk.portfolio.models import Account, Details, Mark
from quantdesk.portfolio.service import BooksInMemory

COSTS = CostService.load()


def track(opens: list[float], closes: list[float]) -> Track:
    days = tuple(date(2026, 3, 2) + timedelta(days=number) for number in range(len(opens)))
    x = np.arange(len(opens), dtype=np.float64)[:, None]
    begins = np.arange(len(opens), dtype=np.float64)
    return Track(x, np.array(opens), np.array(closes), begins, days)


def no_fee(is_buy: bool, shares: float, price: float, day: date) -> float:
    return 0.0


def fee(is_buy: bool, shares: float, price: float, day: date) -> float:
    return share_fee(COSTS, ACME, is_buy, shares, price, day)


def env(one: Track, fees: object = no_fee, spread: float = 0.0, cash: float = 10_000) -> TradingEnv:
    return TradingEnv(one, fees, cash=cash, spread=spread)  # type: ignore[arg-type]


def test_by_hand() -> None:
    world = env(track([99, 100, 110, 120], [100, 105, 115, 100]))
    first = world.reset()
    assert first.tolist() == [0, 0]  # the feature of the day, and nothing is held
    state, reward, is_over = world.step(1)  # decided after day 0, bought at 100 on day 1
    assert world.deals == [Deal(date(2026, 3, 3), True, 99, 100.0, 0.0)]
    assert world.equity == pytest.approx(10_000 + 99 * 5)
    assert reward == pytest.approx(world.equity / 10_000 - 1)
    assert (state.tolist(), is_over) == ([1, 1], False)
    world.step(1)  # it goes on holding, and buys nothing more
    assert world.equity == pytest.approx(10_000 + 99 * 15)
    _, _, is_over = world.step(0)  # sold at 120, before the fall
    assert world.deals[1] == Deal(date(2026, 3, 5), False, 99, 120.0, 0.0)
    assert world.equity == pytest.approx(10_000 + 99 * 20)
    assert is_over


def test_the_spread_is_paid_on_both_sides() -> None:
    world = env(track([100] * 3, [100] * 3), spread=0.01)
    world.reset()
    world.step(1)
    world.step(0)
    assert [deal.price for deal in world.deals] == pytest.approx([100.5, 99.5])
    assert world.equity == pytest.approx(10_000 - world.deals[0].shares)
    assert world.costs == pytest.approx(world.deals[0].shares)


@settings(max_examples=40, deadline=None)
@given(st.lists(st.integers(0, 1), min_size=5, max_size=40), st.integers(0, 10**6))
async def test_its_profit_is_the_profit_of_the_ledger(actions: list[int], seed: int) -> None:
    """The same deals, with the real price list, in the ledger that backtests and paper accounts use."""
    random = np.random.default_rng(seed)
    closes = 50 * np.exp(np.cumsum(random.normal(0, 0.03, len(actions) + 1)))
    opens = closes * np.exp(random.normal(0, 0.01, len(closes)))
    one = track(opens.tolist(), closes.tolist())
    world = env(one, fee, 0.0005, 100_000)
    world.reset()
    clock = SimulatedClock(datetime(2026, 3, 2, tzinfo=UTC))
    marks: dict[UUID, Mark] = {}
    account = Account(uuid4(), "sample", Mode.PAPER, clock.now())
    books = BooksInMemory(account, clock, {ACME.id: ACME}, lambda: marks)
    books.add(ledger.deposit(D(100_000), Details(clock.now(), "cash", "t")))
    done = 0
    for number, action in enumerate(actions, 1):
        world.step(action)
        for deal in world.deals[done:]:
            done += 1
            at = datetime.combine(deal.day, time(15), UTC)
            side = Side.BUY if deal.is_buy else Side.SELL
            await books.record_fill(
                account.id,
                Fill(
                    f"f{done}", "c", ACME.id, side, D(deal.shares), D(str(deal.price)), D(str(deal.fee)), at
                ),
                Details(at, "", "t"),
            )
        marks[ACME.id] = Mark(D(str(closes[number])), clock.now())
        value = await books.value(account.id)
        assert value.equity is not None
        assert world.equity == pytest.approx(float(value.equity), abs=1e-4)
        assert world.cash == pytest.approx(float(value.cash), abs=1e-4)
        assert world.cash >= 0
    assert done == len(world.deals) == sum(a != b for a, b in zip([0, *actions], actions, strict=False))


def test_the_fees_are_those_of_the_price_list() -> None:
    day = date(2026, 3, 3)
    assert fee(True, 100, 50, day) == float(
        COSTS.total([COSTS.order(SHARE_FEES, ACME, Side.BUY, D(100), D(50), day)])
    )
    assert fee(False, 100, 50, day) > 0


def test_later_prices_change_nothing_before() -> None:
    random = np.random.default_rng(1)
    prices = (50 * np.exp(np.cumsum(random.normal(0, 0.02, 60)))).tolist()
    one = track(prices, prices)
    two = replace(one, open=np.append(one.open[:40], one.open[40:] * 3), close=one.close * 1)
    two.close[40:] *= 3
    actions = random.integers(0, 2, 59).tolist()
    actions[38] = actions[39] = 1  # it holds the share while the price jumps
    a, b = (play(env(each), actions) for each in (one, two))
    assert a[:39].tolist() == b[:39].tolist()
    assert b[39] > a[39] + 1


def test_what_is_impossible_is_refused() -> None:
    world = env(track([100, 100, 100], [100, 100, 100]))
    with pytest.raises(ModelInputError, match="not begun"):
        world.step(1)
    world.reset()
    with pytest.raises(ModelInputError, match="0 or 1"):
        world.step(2)
    world.step(1)
    world.step(0)
    with pytest.raises(ModelInputError, match="over"):
        world.step(0)
    with pytest.raises(ModelInputError, match="two days"):
        env(track([100], [100]))
    with pytest.raises(ModelInputError, match="above zero"):
        env(track([100, 0], [100, 100]))


def test_a_share_that_is_too_expensive_is_not_bought() -> None:
    world = env(track([20_000] * 3, [20_000] * 3))
    world.reset()
    world.step(1)
    assert not world.deals
    assert world.equity == 10_000
