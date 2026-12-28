"""Compares our records with the broker. The broker is right about what it holds."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from quantdesk.brokers.models import BrokerAccount, BrokerOrder, BrokerPosition
from quantdesk.core.domain import OrderState
from quantdesk.core.ids import ORDER_PREFIX, is_emergency
from quantdesk.orders.lifecycle import AT_BROKER, FINAL
from quantdesk.orders.models import Finding, Problem, SavedOrder

_ZERO = Decimal(0)
_ALWAYS_ALLOWED = Decimal(1)
"""Dollars, for the rounding of small fees (my choice)."""


@dataclass(frozen=True, slots=True)
class Ours:
    orders: Mapping[str, SavedOrder]
    """Those that are open, and those that the broker shows as open."""
    positions: Mapping[UUID, Decimal]
    symbols: Mapping[UUID, str]
    cash: Decimal
    fills_without_fees: int = 0
    open_futures_profit: Decimal = _ZERO
    """The broker pays it every day; our ledger only when the future is closed."""
    trades_not_in_ledger: int = 0


@dataclass(frozen=True, slots=True)
class Theirs:
    orders: Sequence[BrokerOrder]
    positions: Sequence[BrokerPosition]
    account: BrokerAccount


def compare(ours: Ours, theirs: Theirs) -> tuple[Finding, ...]:
    return (
        *_orders(ours, theirs.orders),
        *_trades(ours),
        *_positions(ours, theirs.positions),
        *_cash(ours, theirs),
    )


def _orders(ours: Ours, theirs: Sequence[BrokerOrder]) -> list[Finding]:
    found = []
    for order in theirs:
        known = ours.orders.get(order.client_order_id)
        name = order.client_order_id or order.broker_order_id
        if known is None:
            text = "The broker has an open order that did not come from this application."
            if is_emergency(name):
                text = "An emergency order is still working."
            elif name.startswith(ORDER_PREFIX):
                text = "The broker has an open order of ours that is not in our records."
            found.append(Finding(Problem.UNKNOWN_ORDER, text, name))
        elif known.state in FINAL:
            text = f"This order is still open at the broker, but '{known.state}' in our records."
            found.append(Finding(Problem.ENDED_ORDER, text, name))
    shown = {order.client_order_id for order in theirs}
    for order_id, mine in ours.orders.items():
        if mine.state in {OrderState.UNKNOWN, OrderState.SUBMITTING}:
            found.append(
                Finding(Problem.UNCLEAR_ORDER, "The state of this order is not known yet.", order_id)
            )
        elif mine.state in AT_BROKER and order_id not in shown:
            text = f"The broker no longer shows this order as open, but it is '{mine.state}' in our records."
            found.append(Finding(Problem.UNCLEAR_ORDER, text, order_id))
    return found


def _trades(ours: Ours) -> list[Finding]:
    count = ours.trades_not_in_ledger
    return [Finding(Problem.TRADE, f"{count} trades are not in the ledger yet.")] if count else []


def _positions(ours: Ours, theirs: Sequence[BrokerPosition]) -> list[Finding]:
    found = []
    held: dict[UUID, Decimal] = {}
    names = dict(ours.symbols)
    for item in theirs:
        if item.instrument_id is None:
            text = "The broker holds something that this application does not know."
            found.append(Finding(Problem.POSITION, text, item.symbol, _ZERO, item.quantity))
            continue
        held[item.instrument_id] = held.get(item.instrument_id, _ZERO) + item.quantity
        names[item.instrument_id] = item.symbol
    for instrument_id in sorted(held.keys() | ours.positions.keys(), key=str):
        mine, real = ours.positions.get(instrument_id, _ZERO), held.get(instrument_id, _ZERO)
        if mine != real:
            text = "The broker holds another quantity than our records."
            name = names.get(instrument_id, str(instrument_id))
            found.append(Finding(Problem.POSITION, text, name, mine, real))
    return found


def _cash(ours: Ours, theirs: Theirs) -> list[Finding]:
    allowed = _ALWAYS_ALLOWED * (1 + ours.fills_without_fees)
    real, mine = theirs.account.cash, ours.cash
    lowest, highest = sorted((mine, mine + ours.open_futures_profit))
    if lowest - allowed <= real <= highest + allowed:
        return []
    text = "The cash at the broker is different from our records."
    return [Finding(Problem.CASH, text, theirs.account.currency, mine, real)]
