"""The ledger against numbers worked out by hand, and many random histories that must balance."""

from datetime import UTC, date, datetime
from decimal import Decimal as D
from itertools import count
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk.core.domain import Fill, Side
from quantdesk.instruments.models import Instrument, OptionName, Right
from quantdesk.instruments.models import Kind as InstrumentKind
from quantdesk.portfolio import ledger
from quantdesk.portfolio.errors import LedgerMismatchError, PortfolioError
from quantdesk.portfolio.models import Book, Details, Entry, Holder, Kind, Lot, Transaction

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
EXPIRY = date(2026, 3, 20)
NUMBERS = count()


def share(symbol: str = "ACME") -> Instrument:
    return Instrument(uuid4(), InstrumentKind.SHARE, symbol, "NYSE", "USD", D(1), D("0.01"), START)


def option(right: Right, strike: int, under: Instrument, **changes: Any) -> Instrument:
    name = OptionName("ACME", EXPIRY, right, D(strike))
    values: dict[str, Any] = {
        "id": uuid4(), "kind": InstrumentKind.OPTION, "symbol": name.compact, "exchange": "OPRA",
        "currency": "USD", "multiplier": D(100), "tick_size": D("0.01"), "valid_from": START,
        "underlying_id": under.id, "expiry": EXPIRY, "strike": D(strike), "right": right,
    }  # fmt: skip
    return Instrument(**(values | changes))


ACME = share()
FUTURE = Instrument(
    uuid4(), InstrumentKind.FUTURE, "/ESH6", "CME", "USD", D(50), D("0.25"), START, expiry=EXPIRY
)
PUT, CALL = option(Right.PUT, 50, ACME), option(Right.CALL, 50, ACME)


def details(strategy: UUID | None = None, **changes: Any) -> Details:
    return Details(NOW, f"r{next(NUMBERS)}", "t", strategy, **changes)


class Account:
    """Applies changes one after the other."""

    def __init__(self) -> None:
        self.history: list[Transaction] = []
        self.lots: dict[Holder, Lot] = {}

    def add(self, transaction: Transaction) -> Transaction:
        self.history.append(transaction)
        self.lots = ledger.after(self.lots, [transaction])
        return transaction

    def trade(
        self, item: Instrument, quantity: int | str, price: str, fees: str | None = "0",
        strategy: UUID | None = None,
    ) -> Transaction:  # fmt: skip
        size = D(quantity)
        side = Side.BUY if size > 0 else Side.SELL
        done = Fill(
            uuid4().hex, "o", item.id, side, abs(size), D(price), None if fees is None else D(fees), NOW
        )
        return self.add(ledger.fill(item, done, self.lots, details(strategy)))

    def total(self, book: Book) -> Any:
        return sum((item.total(book) for item in self.history), D(0))

    @property
    def cash(self) -> Any:
        return self.total(Book.CASH)

    @property
    def profit(self) -> Any:
        return -self.total(Book.TRADING_PROFIT)

    def lot(self, item: Instrument, strategy: UUID | None = None) -> Any:
        found = self.lots.get(Holder(item.id, strategy), Lot())
        return found.quantity, found.cost


def numbers(*values: int | str) -> tuple[D, ...]:
    return tuple(D(value) for value in values)


# ---- by hand ----


def test_partial_fills_by_hand() -> None:
    """Buy 100 at 10 in two parts, sell 30, then 70."""
    a = Account()
    a.trade(ACME, 40, "10.00", "0.10")
    a.trade(ACME, 60, "10.50", "0.15")
    assert a.lot(ACME) == numbers(100, 1030)  # the average is 10.30
    assert a.cash == D("-1030.25")
    a.trade(ACME, -30, "11.00", "0.05")
    assert a.lot(ACME) == numbers(70, 721)
    assert a.profit == 21  # 330 - 309
    a.trade(ACME, -70, "10.00")
    assert a.lots == {}
    assert a.profit == 0  # 21 - 21
    assert a.cash == D("-0.30") == -a.total(Book.FEES)


def test_a_short_position_by_hand() -> None:
    a = Account()
    a.trade(ACME, -100, "20")
    assert (a.lot(ACME), a.cash) == (numbers(-100, -2000), 2000)
    a.trade(ACME, 40, "15")
    assert (a.lot(ACME), a.profit) == (numbers(-60, -1200), 200)
    a.trade(ACME, 60, "25")
    assert (a.lots, a.profit, a.cash) == ({}, -100, -100)


def test_a_fill_that_goes_through_zero_is_divided() -> None:
    a = Account()
    a.trade(ACME, 100, "10")
    a.trade(ACME, -150, "12")
    assert (a.lot(ACME), a.profit, a.cash) == (numbers(-50, -600), 200, 800)


def test_nothing_small_stays_behind() -> None:
    """A third of 100 has no exact value. The last sale still takes all that is left."""
    a = Account()
    a.trade(ACME, 3, "33.33333")
    for _ in range(3):
        a.trade(ACME, -1, "33.33333")
    assert a.lots == {}
    assert a.cash == -a.total(Book.TRADING_PROFIT) == a.profit
    assert abs(a.profit) < D("0.000001")
    assert a.total(Book.HOLDINGS) == 0


def test_an_option_counts_for_100_shares() -> None:
    a = Account()
    a.trade(CALL, 2, "1.50", "1.30")
    assert (a.lot(CALL), a.cash) == (numbers(2, 300), D("-301.30"))
    a.trade(CALL, -1, "2.00")
    assert (a.lot(CALL), a.profit) == (numbers(1, 150), 50)


def test_a_future_moves_only_its_profit_into_cash() -> None:
    a = Account()
    a.trade(FUTURE, 2, "5000", "4.50")
    assert (a.lot(FUTURE), a.cash) == (numbers(2, 500_000), D("-4.50"))
    assert a.total(Book.FUTURES_VALUE) == -500_000
    a.trade(FUTURE, -1, "5010")
    assert (a.lot(FUTURE), a.profit, a.cash) == (numbers(1, 250_000), 500, D("495.50"))
    a.trade(FUTURE, -2, "4990")
    assert (a.lot(FUTURE), a.profit) == (numbers(-1, -249_500), 0)
    a.trade(FUTURE, 1, "4980")
    assert (a.lots, a.profit, a.total(Book.FUTURES_VALUE)) == ({}, 500, 0)
    assert a.cash == D("495.50")


def test_splits_by_hand() -> None:
    a = Account()
    a.trade(ACME, 101, "30")
    a.add(ledger.split(ACME, ACME, D(3), a.lots, details()))
    assert a.lot(ACME) == numbers(303, 3030)
    a.add(ledger.split(ACME, ACME, D("0.1"), a.lots, details()))  # 1 for 10
    assert a.lot(ACME) == numbers("30.3", 3030)
    assert (a.cash, a.profit) == (-3030, 0)
    a.add(ledger.cash_for_fraction(ACME, D("0.3"), D(33), a.lots, details()))
    assert a.lot(ACME) == numbers(30, 3000)
    assert (a.cash, a.profit) == (-2997, 3)


def test_a_split_changes_an_option_into_another_contract() -> None:
    a, new = Account(), option(Right.PUT, 25, ACME)
    a.trade(PUT, -3, "2")
    a.add(ledger.split(PUT, new, D(2), a.lots, details()))
    assert (a.lot(PUT), a.lot(new)) == (numbers(0, 0), numbers(-6, -600))


def test_assignment_of_a_sold_put_by_hand() -> None:
    """Sold for 200, then 100 shares are bought at 50. Sold at 47 the sum is -100."""
    a = Account()
    a.trade(PUT, -1, "2")
    a.add(ledger.settle_option(Kind.ASSIGNMENT, PUT, ACME, D(1), a.lots, details()))
    assert (a.lot(PUT), a.lot(ACME)) == (numbers(0, 0), numbers(100, 5000))
    assert (a.cash, a.profit) == (-4800, 200)
    a.trade(ACME, -100, "47")
    assert (a.cash, a.profit) == (-100, -100)


def test_assignment_of_a_covered_call_by_hand() -> None:
    """Shares bought at 45 are delivered at 50; the premium was 150."""
    a = Account()
    a.trade(ACME, 200, "45")
    a.trade(CALL, -2, "1.50")
    a.add(ledger.settle_option(Kind.ASSIGNMENT, CALL, ACME, D(1), a.lots, details()))
    assert (a.lot(CALL), a.lot(ACME)) == (numbers(-1, -150), numbers(100, 4500))
    assert a.profit == 650
    assert a.cash == -9000 + 300 + 5000


@pytest.mark.parametrize(
    ("item", "shares", "cost", "cash"), [(CALL, 100, 5000, -5100), (PUT, -100, -5000, 4900)]
)
def test_exercise_by_hand(item: Instrument, shares: int, cost: int, cash: int) -> None:
    a = Account()
    a.trade(item, 1, "1")
    a.add(ledger.settle_option(Kind.EXERCISE, item, ACME, D(1), a.lots, details()))
    assert (a.lot(ACME), a.cash, a.profit) == (numbers(shares, cost), cash, -100)


def test_options_that_end_without_value() -> None:
    a = Account()
    a.trade(PUT, -2, "1")
    a.trade(CALL, 1, "3")
    a.add(ledger.settle_option(Kind.EXPIRY, PUT, ACME, D(2), a.lots, details()))
    a.add(ledger.settle_option(Kind.EXPIRY, CALL, ACME, D(1), a.lots, details()))
    assert (a.lots, a.profit, a.cash) == ({}, -100, -100)


def test_an_assignment_takes_from_each_strategy_what_it_sold() -> None:
    a, first, second = Account(), *sorted((uuid4(), uuid4()), key=str)
    a.trade(PUT, -1, "2", strategy=first)
    a.trade(PUT, -2, "3", strategy=second)
    a.add(ledger.settle_option(Kind.ASSIGNMENT, PUT, ACME, D(2), a.lots, details()))
    assert (a.lot(PUT, first), a.lot(ACME, first)) == (numbers(0, 0), numbers(100, 5000))
    assert (a.lot(PUT, second), a.lot(ACME, second)) == (numbers(-1, -300), numbers(100, 5000))


def test_dividends_interest_and_late_fees() -> None:
    a = Account()
    a.add(ledger.deposit(D(10_000), details()))
    a.trade(ACME, 100, "10", None)
    assert a.history[-1].fees_known is False
    a.add(ledger.dividend(ACME, D("0.25"), a.lots, details()))
    a.add(ledger.fee(D("0.35"), details(), Holder(ACME.id)))
    a.add(ledger.interest(D("-1.20"), details()))
    assert a.cash == D("9000") + 25 - D("0.35") - D("1.20")
    a.trade(ACME, -200, "10")
    a.add(ledger.dividend(ACME, D("0.25"), a.lots, details()))
    assert a.total(Book.DIVIDENDS) == 0  # 25 received, 25 paid while short
    a.add(ledger.deposit(D(-500), details()))
    assert -a.total(Book.DEPOSITS) == 9_500


def test_a_correction_is_visible_and_needs_a_person_and_a_reason() -> None:
    a = Account()
    a.trade(ACME, 100, "10")
    by: dict[str, Any] = {"recorded_by": uuid4(), "reason": "bought by hand in the app of the broker"}
    a.add(ledger.correction(ACME, D(10), D(-105), a.lots, details(**by)))
    assert a.lot(ACME) == numbers(110, 1100)
    assert a.total(Book.CORRECTIONS) == 5  # it cost 105 and is worth 100 here
    a.add(ledger.correction(ACME, D(-110), D(0), a.lots, details(**by)))
    assert a.lots == {}
    incomplete: list[dict[str, Any]] = [{}, {"recorded_by": uuid4()}, {"reason": "x"}]
    for missing in incomplete:
        with pytest.raises(PortfolioError, match="person and a reason"):
            ledger.correction(ACME, D(1), D(0), {}, details(**missing))
    with pytest.raises(PortfolioError, match="nothing to correct"):
        ledger.correction(ACME, D(0), D(0), {}, details(**by))


# ---- refused ----


def test_entries_that_do_not_balance_are_refused() -> None:
    good = (Entry(Book.CASH, D(1)), Entry(Book.DEPOSITS, D(-1)))
    Transaction(Kind.DEPOSIT, details(), good)
    bad: list[tuple[Entry, ...]] = [
        (),
        good[:1],
        (good[0], Entry(Book.DEPOSITS, D("-0.99"))),
        (good[0], Entry(Book.DEPOSITS, D(-1), "INR")),
        (Entry(Book.CASH, D("NaN")), Entry(Book.DEPOSITS, D("NaN"))),
        (Entry(Book.CASH, D(1)), Entry(Book.HOLDINGS, D(-1))),
    ]
    for entries in bad:
        with pytest.raises(LedgerMismatchError):
            Transaction(Kind.DEPOSIT, details(), entries)


def test_impossible_events_are_refused() -> None:
    a = Account()
    a.trade(ACME, 10, "10")
    a.trade(PUT, 1, "1")
    odd = option(Right.PUT, 50, ACME, adjusted=True)
    a.trade(odd, 1, "1")
    settle = ledger.settle_option
    attempts: list[Any] = [
        lambda: ledger.deposit(D(0), details()),
        lambda: ledger.split(CALL, CALL, D(2), a.lots, details()),
        lambda: ledger.split(ACME, ACME, D(0), a.lots, details()),
        lambda: ledger.dividend(ACME, D("NaN"), a.lots, details()),
        lambda: ledger.cash_for_fraction(ACME, D(1), D(5), a.lots, details()),
        lambda: settle(Kind.ASSIGNMENT, PUT, ACME, D(1), a.lots, details()),  # it was bought, not sold
        lambda: settle(Kind.EXERCISE, PUT, ACME, D(2), a.lots, details()),
        lambda: settle(Kind.EXERCISE, PUT, share("OTHR"), D(1), a.lots, details()),
        lambda: settle(Kind.EXERCISE, odd, ACME, D(1), a.lots, details()),
        lambda: ledger.fill(CALL, Fill("f", "o", ACME.id, Side.BUY, D(1), D(1), D(0), NOW), {}, details()),
    ]
    for attempt in attempts:
        with pytest.raises(PortfolioError):
            attempt()


# ---- many random histories ----

PRICE = st.decimals(min_value=D("0.0001"), max_value=5_000, places=4)
TRADE = st.tuples(
    st.sampled_from([ACME, CALL, FUTURE]),
    st.decimals(min_value=-500, max_value=500, places=3).filter(bool),
    PRICE,
    st.decimals(min_value=0, max_value=20, places=4),
    st.sampled_from([None, UUID(int=1)]),
)


@settings(max_examples=300)
@given(st.lists(TRADE, min_size=1, max_size=25), PRICE)
def test_every_history_balances_and_explains_the_account_value(trades: list[Any], last: D) -> None:
    a = Account()
    a.add(ledger.deposit(D(1_000_000), details()))
    held: dict[Holder, D] = {}
    spent = D(0)
    for item, size, price, fees, strategy in trades:
        a.trade(item, str(size), str(price), str(fees), strategy)
        key = Holder(item.id, strategy)
        held[key] = held.get(key, D(0)) + size
        spent += size * price * item.multiplier + fees
    assert sum((a.total(book) for book in Book), D(0)) == 0
    assert {key: lot.quantity for key, lot in a.lots.items()} == {k: v for k, v in held.items() if v}
    assert ledger.after({}, a.history) == a.lots
    known = {item.id: item for item in (ACME, CALL, FUTURE)}
    value = sum((q * last * known[key.instrument_id].multiplier for key, q in held.items()), D(0))
    equity = a.cash + a.total(Book.FUTURES_VALUE) + value
    assert equity == 1_000_000 - spent + value
    open_profit = value - a.total(Book.HOLDINGS)
    assert equity == 1_000_000 + a.profit + open_profit - a.total(Book.FEES)
