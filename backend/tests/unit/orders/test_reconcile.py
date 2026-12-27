"""The comparison alone: which differences are found, and what is allowed."""

from decimal import Decimal as D
from typing import Any

import pytest
from order_samples import ACCOUNT, ACME, NOW, OTHER, intent

from quantdesk.brokers.models import BrokerAccount, BrokerOrder, BrokerPosition
from quantdesk.core.domain import OrderState as S
from quantdesk.orders.models import Problem, SavedOrder
from quantdesk.orders.reconcile import Ours, Theirs, compare

MINE = SavedOrder(intent(5), S.ACCEPTED, NOW, NOW)


def ours(**changes: Any) -> Ours:
    values: dict[str, Any] = {"orders": {}, "positions": {}, "symbols": {ACME.id: "ACME"}, "cash": D(1000)}
    return Ours(**(values | changes))


def theirs(*orders: BrokerOrder, cash: str = "1000", held: tuple[BrokerPosition, ...] = ()) -> Theirs:
    account = BrokerAccount(ACCOUNT, D(cash), D(cash), "USD", trading_blocked=False, as_of=NOW)
    return Theirs(orders, held, account)


def at_broker(name: str = MINE.id) -> BrokerOrder:
    return BrokerOrder(name, "b-1", MINE.intent.legs, D(1), S.ACCEPTED, (D(0),), NOW)


def found(mine: Ours, real: Theirs) -> list[tuple[Problem, str]]:
    return [(item.problem, item.subject) for item in compare(mine, real)]


def saved(state: S) -> dict[str, SavedOrder]:
    return {MINE.id: SavedOrder(MINE.intent, state, NOW, NOW)}


def test_everything_agrees() -> None:
    held = (BrokerPosition(ACME.id, "ACME", D(3)), BrokerPosition(ACME.id, "ACME", D(2)))
    mine = ours(orders={MINE.id: MINE}, positions={ACME.id: D(5)})
    assert compare(mine, theirs(at_broker(), held=held)) == ()


@pytest.mark.parametrize(
    ("orders", "real", "result"),
    [
        ({}, ["hand"], [(Problem.UNKNOWN_ORDER, "hand")]),
        ({}, ["qd-x"], [(Problem.UNKNOWN_ORDER, "qd-x")]),
        ({}, [""], [(Problem.UNKNOWN_ORDER, "b-1")]),
        (saved(S.CANCELLED), [MINE.id], [(Problem.ENDED_ORDER, MINE.id)]),
        (saved(S.ACCEPTED), [], [(Problem.UNCLEAR_ORDER, MINE.id)]),
        (saved(S.UNKNOWN), [], [(Problem.UNCLEAR_ORDER, MINE.id)]),
        (saved(S.SUBMITTING), [MINE.id], [(Problem.UNCLEAR_ORDER, MINE.id)]),
        (saved(S.APPROVED), [], []),
        (saved(S.CANCEL_REQUESTED), [MINE.id], []),
    ],
)
def test_orders(orders: dict[str, SavedOrder], real: list[str], result: list[tuple[Problem, str]]) -> None:
    assert found(ours(orders=orders), theirs(*map(at_broker, real))) == result


def test_positions() -> None:
    held = (BrokerPosition(ACME.id, "ACME", D(7)), BrokerPosition(None, "ODD", D(1)))
    differences = compare(ours(positions={ACME.id: D(5), OTHER.id: D(-2)}), theirs(held=held))
    assert {(d.subject, d.ours, d.theirs) for d in differences} == {
        ("ODD", D(0), D(1)),
        ("ACME", D(5), D(7)),
        (str(OTHER.id), D(-2), D(0)),
    }
    short = (BrokerPosition(ACME.id, "ACME", D(-5)),)
    assert found(ours(positions={ACME.id: D(5)}), theirs(held=short)) == [(Problem.POSITION, "ACME")]


@pytest.mark.parametrize(
    ("changes", "cash", "agrees"),
    [
        ({}, "1001", True),
        ({}, "999", True),
        ({}, "1001.01", False),
        ({}, "998.99", False),
        ({"fills_without_fees": 2}, "997", True),
        ({"fills_without_fees": 2}, "996.99", False),
        ({"open_futures_profit": D(500)}, "1501", True),
        ({"open_futures_profit": D(500)}, "1000", True),
        ({"open_futures_profit": D(500)}, "998", False),
        ({"open_futures_profit": D(-500)}, "499", True),
        ({"open_futures_profit": D(-500)}, "1002", False),
    ],
)
def test_cash(changes: dict[str, Any], cash: str, agrees: bool) -> None:
    assert (found(ours(**changes), theirs(cash=cash)) == []) is agrees


def test_trades_that_are_not_in_the_ledger() -> None:
    assert found(ours(trades_not_in_ledger=2), theirs()) == [(Problem.TRADE, "")]
