"""The value of an account from its positions, sums and prices."""

from datetime import UTC, date, datetime
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

from quantdesk.instruments.models import Instrument, Kind, OptionName, Right
from quantdesk.portfolio.models import AccountValue, Book, Greeks, Holder, Lot, Mark
from quantdesk.portfolio.service import valued

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
EXPIRY = date(2026, 3, 20)
ACME = Instrument(uuid4(), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), START)
FUTURE = Instrument(uuid4(), Kind.FUTURE, "/ESH6", "CME", "USD", D(50), D("0.25"), START, expiry=EXPIRY)
CALL = Instrument(
    uuid4(), Kind.OPTION, OptionName("ACME", EXPIRY, Right.CALL, D(50)).compact, "OPRA", "USD", D(100),
    D("0.01"), START, None, ACME.id, EXPIRY, D(50), Right.CALL,
)  # fmt: skip
ITEMS = {item.id: item for item in (ACME, FUTURE, CALL)}
LOTS = {
    Holder(ACME.id): Lot(D(100), D(4500)),
    Holder(CALL.id): Lot(D(-2), D(-300)),
    Holder(FUTURE.id): Lot(D(1), D(250_000)),
}
MARKS = {
    ACME.id: Mark(D(47), NOW),
    CALL.id: Mark(D("1.20"), NOW, D("0.4"), D("0.05"), D("-0.02"), D("0.06")),
    FUTURE.id: Mark(D(5010), NOW),
}


def value(**changes: Any) -> AccountValue:
    totals = dict.fromkeys(Book, D(0)) | {
        Book.CASH: D(5790), Book.DEPOSITS: D(-10_000), Book.FEES: D(10), Book.TRADING_PROFIT: D(0),
        Book.DIVIDENDS: D(-25), Book.INTEREST: D(3), Book.CORRECTIONS: D(1),
    }  # fmt: skip
    parts: dict[str, Any] = {"lots": LOTS, "totals": totals, "items": ITEMS, "marks": MARKS} | changes
    return valued(uuid4(), NOW, **parts)


def test_every_kind_by_hand() -> None:
    found = value()
    held = {item.symbol: item for item in found.held}
    share, future, call = held["ACME"], held["/ESH6"], held[CALL.symbol]
    assert (share.average_price, share.value, share.open_profit) == (D(45), D(4700), D(200))
    assert (call.average_price, call.value, call.open_profit) == (D("1.5"), D(-240), D(60))
    # nothing was paid for the future, so its value is its profit: 10 points of 50 dollars
    assert (future.average_price, future.value, future.open_profit) == (D(5000), D(500), D(500))
    assert (found.equity, found.open_profit) == (D(5790 + 4700 - 240 + 500), D(760))
    assert (found.deposits, found.fees, found.dividends) == (D(10_000), D(10), D(25))
    assert (found.interest, found.corrections, found.closed_profit) == (D(-3), D(-1), D(0))


def test_a_missing_price_is_never_zero() -> None:
    for missing in ({}, {CALL.id: Mark(None)}):
        found = value(marks={**{ACME.id: MARKS[ACME.id], FUTURE.id: MARKS[FUTURE.id]}, **missing})
        assert (found.equity, found.open_profit) == (None, None)
        assert found.cash == 5790
        call = next(item for item in found.held if item.symbol == CALL.symbol)
        assert (call.price, call.value, call.open_profit) == (None, None, None)


def test_greeks_are_added_for_each_underlying() -> None:
    found = value().greeks
    assert found[ACME.id] == Greeks(D(100) - D(80), D(-10), D(4), D(-12))
    assert found[FUTURE.id] == Greeks(D(50), D(0), D(0), D(0))
    unknown = value(marks={**MARKS, CALL.id: Mark(D(1))}).greeks
    assert unknown[ACME.id] == Greeks(None, None, None, None)
    assert value(marks={}).greeks[ACME.id].delta is None


def test_an_empty_account_is_worth_its_cash() -> None:
    found = value(lots={})
    assert (found.equity, found.held, found.open_profit, found.greeks) == (D(5790), (), D(0), {})
