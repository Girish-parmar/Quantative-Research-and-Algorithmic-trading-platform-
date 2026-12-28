"""Trades found in the ledger, their numbers by hand, and where the profit came from."""

from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from ledger_samples import ACME, CALL, FUTURE, NOW, PUT, Account, details

from quantdesk.core.domain import Bar
from quantdesk.instruments.models import Instrument
from quantdesk.performance.attribution import by_greek, by_strategy
from quantdesk.performance.errors import PerformanceError
from quantdesk.performance.models import Excursion, GreekPoint, Strength, Trade
from quantdesk.performance.trades import excursion, find_trades, likely_range, summarise
from quantdesk.portfolio import ledger
from quantdesk.portfolio.models import AccountValue, Book, Holder, Kind, Mark
from quantdesk.portfolio.service import valued

ONE, TWO, ENTRY, OTHER = (UUID(int=n) for n in range(1, 5))
SIZES = {item.id: item.multiplier for item in (ACME, CALL, PUT, FUTURE)}


def values(*found: Any) -> Any:
    """Whole numbers and decimals may be compared."""
    return found


def results(account: Account) -> list[D | None]:
    return [trade.result for trade in find_trades(account.saved)]


def test_a_trade_with_partial_fills_and_fees() -> None:
    a = Account()
    a.trade(ACME, 40, "10", "0.40", ONE, ENTRY)
    a.minute = 1
    a.trade(ACME, 60, "11", "0.60", ONE, ENTRY)
    a.minute = 9
    a.trade(ACME, -50, "12", "0.50", ONE, ENTRY)
    (trade,) = find_trades(a.saved)
    assert (trade.closed_at, trade.result, trade.held) == (None, None, {ACME.id: D(50)})
    a.minute = 30
    a.trade(ACME, -50, "9", "0.50", ONE, ENTRY)
    (trade,) = find_trades(a.saved)
    assert trade.result == -400 - 660 + 600 + 450 - 2
    assert (trade.fees, trade.closed_at, trade.opened_at) == (D(2), a.now, NOW)
    assert (trade.id, trade.last_number, trade.entry_id) == (a.saved[0].id, 4, ENTRY)


def test_each_entry_is_its_own_trade_although_the_cost_is_shared() -> None:
    a = Account()
    a.trade(ACME, 100, "10", strategy=ONE, entry=ENTRY)
    a.trade(ACME, 100, "20", strategy=ONE, entry=OTHER)
    a.trade(ACME, -100, "15", strategy=ONE, entry=ENTRY)
    a.trade(ACME, -100, "15", strategy=ONE, entry=OTHER)
    assert results(a) == [500, -500]
    assert a.profit == 0


def test_trades_by_hand_close_the_oldest_first_and_can_turn_around() -> None:
    a = Account()
    a.trade(ACME, 100, "10")
    a.trade(ACME, 50, "11")  # adds to the same trade
    a.trade(ACME, -200, "12", "2")  # closes it and sells 50 short
    a.trade(ACME, 50, "13")
    assert results(a) == [150 * 12 - 1000 - 550 - 2, -50]
    a.trade(ACME, 10, "10", strategy=ONE, entry=ENTRY)
    a.trade(ACME, 10, "20", strategy=ONE, entry=OTHER)
    a.trade(ACME, -15, "30", strategy=ONE)  # no step told which one
    first, second = find_trades(a.saved)[2:]
    assert values(first.result, second.held) == (200, {ACME.id: D(5)})


def test_an_assignment_belongs_to_the_trade_of_the_option() -> None:
    a = Account()
    a.trade(PUT, -1, "2", strategy=ONE, entry=ENTRY)
    a.add(ledger.settle_option(Kind.ASSIGNMENT, PUT, ACME, D(1), a.lots, details()))
    (trade,) = find_trades(a.saved)
    assert (trade.held, trade.result) == ({ACME.id: D(100)}, None)
    a.trade(ACME, -100, "47", strategy=ONE, entry=ENTRY)
    assert results(a) == [-100]


def test_a_called_share_and_its_option_become_one_trade() -> None:
    """45 to 50 on 100 shares, 150 for the call, 1 for fees that came later."""
    a = Account()
    a.trade(ACME, 100, "45")
    fill = a.trade(CALL, -1, "1.50", None)
    a.add(ledger.settle_option(Kind.ASSIGNMENT, CALL, ACME, D(1), a.lots, details()))
    late = details(reference=f"fee/{fill.details.reference}")
    a.add(ledger.fee(D(1), late, Holder(CALL.id)))
    (trade,) = find_trades(a.saved)
    assert values(trade.result, trade.fees, trade.instruments) == (649, 1, {ACME.id, CALL.id})


def test_dividends_and_splits_are_shared_by_quantity() -> None:
    a = Account()
    a.trade(ACME, 30, "10", strategy=ONE, entry=ENTRY)
    a.trade(ACME, 10, "10", strategy=ONE, entry=OTHER)
    a.add(ledger.dividend(ACME, D(1), a.lots, details()))
    assert [t.dividends for t in find_trades(a.saved)] == [30, 10]
    a.trade(ACME, -30, "10", strategy=ONE, entry=ENTRY)
    a.add(ledger.split(ACME, ACME, D(2), a.lots, details()))
    a.trade(ACME, -20, "6", strategy=ONE, entry=OTHER)
    assert results(a) == [30, 10 + 20]


def test_a_future_and_a_correction() -> None:
    a = Account()
    a.trade(FUTURE, 1, "5000", "2")
    a.trade(FUTURE, -1, "5010", "2")
    by: dict[str, Any] = {"recorded_by": uuid4(), "reason": "seen at the broker"}
    a.add(ledger.correction(ACME, D(5), D(0), a.lots, details(**by)))
    a.trade(ACME, -5, "10")
    assert results(a) == [496, 50]


# ---- numbers over many trades ----


def closed(*money: int, minutes: int = 10) -> list[Trade]:
    return [
        Trade(uuid4(), ONE, None, NOW, NOW + timedelta(minutes=minutes * n), money=D(m), fees=D(1))
        for n, m in enumerate(money, 1)
    ]


def test_trade_numbers_by_hand() -> None:
    open_one = Trade(uuid4(), ONE, None, NOW)
    found = summarise([*closed(100, -50, -30, 200, 0, -20, -20, -60), open_one])
    assert (found.trades, found.open_trades, found.wins, found.losses) == (8, 1, 2, 5)
    assert found.win_rate == 0.25
    assert values(found.average_win, found.average_loss, found.expectancy) == (150, -36, 15)
    assert found.profit_factor == pytest.approx(300 / 180)
    assert values(found.largest_win, found.largest_loss, found.longest_losing_streak) == (200, -60, 3)
    assert values(found.result, found.fees, found.average_time) == (120, 8, timedelta(minutes=45))
    # squared distances from 15: 7225 + 4225 + 2025 + 34225 + 225 + 1225 + 1225 + 5625 = 56000
    error = (56000 / 7 / 8) ** 0.5
    assert found.t_statistic == pytest.approx(15 / error)
    assert found.expectancy_range == pytest.approx((15 - 1.96 * error, 15 + 1.96 * error))


def test_the_likely_range_of_the_win_rate() -> None:
    """Known values of the Wilson range for 8 of 10."""
    assert likely_range(8, 10) == pytest.approx((0.4902, 0.9433), abs=1e-4)
    assert likely_range(0, 5)[0] == 0
    assert likely_range(5, 5)[1] == 1


def test_too_few_trades_are_weak_evidence() -> None:
    assert summarise([]).evidence.strength is Strength.NONE
    good = [100, 90, 110, -10, 95]
    few = summarise(closed(*(good * 5), 100, 90, 110, -10))
    assert few.trades == 29
    assert few.evidence.strength is Strength.WEAK
    assert few.evidence.reasons == ("Only 29 closed trades. At least 30 are needed.",)
    assert summarise(closed(*(good * 6))).evidence.strength is Strength.ENOUGH_FOR_TESTS
    chance = summarise(closed(*([100, -99] * 20)))
    assert (chance.evidence.strength, chance.evidence.reasons) == (
        Strength.WEAK, ("The average result can be chance.",),
    )  # fmt: skip
    bad = summarise(closed(*([-100, -90] * 20)))
    assert bad.evidence.strength is Strength.WEAK
    single = summarise(closed(5))
    assert (single.t_statistic, single.profit_factor, single.average_loss) == (None, None, None)


# ---- best and worst ----


def bar(item: Instrument, minute: int, low: str, high: str, close: str) -> Bar:
    start = NOW + timedelta(minutes=minute)
    end = start + timedelta(minutes=1)
    return Bar(item.id, start, end, end, D(close), D(high), D(low), D(close), D(1))


def test_best_and_worst_by_hand() -> None:
    a = Account()
    a.trade(ACME, 100, "10", "1")
    a.minute = 3
    a.trade(ACME, -50, "11", "1")
    a.minute = 5
    a.trade(ACME, -50, "10.50", "1")
    (trade,) = find_trades(a.saved)
    bars = {
        ACME.id: [
            bar(ACME, -1, "1", "99", "10"),  # ends when it was bought: only the close counts
            bar(ACME, 0, "9", "10.2", "10"),  # worst: 900 - 1001
            bar(ACME, 1, "10", "11.5", "11"),  # best: 1150 - 1001
            bar(ACME, 3, "8", "10.9", "10.6"),  # 400 + 550 - 1002 = -52
            bar(ACME, 5, "1", "99", "10"),  # it was already sold
        ]
    }
    assert excursion(trade, bars, SIZES) == Excursion(D(149), D(-101), 4)
    assert trade.result == 72
    assert excursion(trade, {ACME.id: []}, SIZES) is None


def test_two_legs_use_closing_prices_of_the_same_minute() -> None:
    a = Account()
    a.trade(ACME, 100, "50", entry=ENTRY)
    a.trade(CALL, -1, "2", entry=ENTRY)
    (trade,) = find_trades(a.saved)
    bars = {
        ACME.id: [bar(ACME, 0, "1", "99", "52"), bar(ACME, 1, "1", "99", "40")],
        CALL.id: [bar(CALL, 0, "1", "9", "3")],
    }
    assert excursion(trade, bars, SIZES) == Excursion(D(100), D(100), 1)


# ---- where the profit came from ----


def value(account: Account, marks: dict[UUID, Mark]) -> AccountValue:
    totals = {book: account.total(book) for book in Book}
    items = {item.id: item for item in (ACME, CALL, PUT, FUTURE)}
    return valued(uuid4(), NOW, account.lots, totals, items, marks)


def test_all_parts_together_are_the_profit() -> None:
    a = Account()
    a.add(ledger.deposit(D(10_000), details()))
    a.trade(ACME, 100, "10", "1", ONE)
    a.trade(ACME, -40, "12", "1", ONE)
    a.trade(CALL, -1, "2", "1", TWO)
    a.add(ledger.interest(D(-3), details()))
    a.add(ledger.fee(D(5), details()))
    now = value(a, {ACME.id: Mark(D(11)), CALL.id: Mark(D(1))})
    found = by_strategy(a.saved, now)
    one, two = found.parts
    assert values(one.strategy_version_id, one.closed_profit, one.open_profit, one.fees) == (ONE, 80, 60, 2)
    assert values(one.total, two.total) == (138, 99)
    assert values(found.total, found.before_costs) == (138 + 99 - 8, 240)
    assert now.equity is not None
    assert found.total == now.equity - now.deposits
    unknown = by_strategy(a.saved, value(a, {ACME.id: Mark(D(11))}))
    assert values(unknown.parts[0].total, unknown.parts[1].total) == (138, None)
    assert (unknown.total, unknown.before_costs) == (None, None)


TRADE = st.tuples(
    st.sampled_from([ACME, CALL, FUTURE]), st.integers(-20, 20).filter(bool), st.integers(1, 100),
    st.sampled_from([None, ONE, TWO]), st.sampled_from([None, ENTRY, OTHER]),
)  # fmt: skip


@settings(max_examples=300)
@given(st.lists(TRADE, max_size=25))
def test_all_trades_together_are_the_profit_of_the_account(trades: list[Any]) -> None:
    a = Account()
    for item, size, price, strategy, entry in trades:
        a.trade(item, size, str(price), "0.5", strategy, entry)
    marks = {item.id: Mark(D(7)) for item in (ACME, CALL, FUTURE)}
    now, found = value(a, marks), find_trades(a.saved)
    held: dict[Holder, D] = {}
    for trade in found:
        for item, quantity in trade.held.items():
            key = Holder(item, trade.strategy_version_id)
            held[key] = held.get(key, D(0)) + quantity
    assert {k: q for k, q in held.items() if q} == {k: lot.quantity for k, lot in a.lots.items()}
    worth = sum((q * 7 * SIZES[key.instrument_id] for key, q in held.items()), D(0))
    assert (
        sum((trade.money for trade in found), D(0)) + worth == now.equity == by_strategy(a.saved, now).total
    )


def point(at: datetime, price: float, volatility: float, worth: float) -> GreekPoint:
    return GreekPoint(at, price, volatility, worth, delta=50, gamma=4, vega=1000, theta=-730)


def test_the_greeks_explain_one_day_by_hand() -> None:
    """2 dollars up, volatility down by 1 point, one day: 100 + 8 - 10 - 2 = 96 of 99."""
    before, after = point(NOW, 100, 0.30, 500), point(NOW + timedelta(days=1), 102, 0.29, 599)
    found = by_greek(before, after)
    parts = (found.delta, found.gamma, found.vega, found.theta, found.rest)
    assert parts == pytest.approx((100, 8, -10, -2, 3))
    with pytest.raises(PerformanceError, match="later"):
        by_greek(after, before)
