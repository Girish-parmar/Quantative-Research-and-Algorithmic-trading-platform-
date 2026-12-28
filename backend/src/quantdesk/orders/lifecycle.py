"""The order state machine, and how a broker message changes an order.

Messages can be repeated, late or in the wrong order. So a message only ever moves an order forward.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from quantdesk.core.domain import OrderState as S
from quantdesk.core.state_machine import StateMachine

if TYPE_CHECKING:
    from quantdesk.brokers.models import BrokerOrder
    from quantdesk.orders.models import SavedOrder

NEXT: dict[S, frozenset[S]] = {
    S.CREATED: frozenset({S.RISK_REFUSED, S.APPROVED}),
    S.RISK_REFUSED: frozenset(),
    S.APPROVED: frozenset({S.WAITING_FOR_OWNER, S.SUBMITTING}),
    S.WAITING_FOR_OWNER: frozenset({S.SUBMITTING, S.RISK_REFUSED, S.DECLINED, S.EXPIRED}),
    S.DECLINED: frozenset(),
    S.SUBMITTING: frozenset({S.ACCEPTED, S.REJECTED, S.UNKNOWN}),
    S.UNKNOWN: frozenset(
        {S.ACCEPTED, S.PARTLY_FILLED, S.FILLED, S.CANCELLED, S.REJECTED, S.EXPIRED, S.NOT_RECEIVED}
    ),
    S.NOT_RECEIVED: frozenset(),
    S.ACCEPTED: frozenset(
        {S.PARTLY_FILLED, S.FILLED, S.CANCEL_REQUESTED, S.CANCELLED, S.REJECTED, S.EXPIRED}
    ),
    S.REJECTED: frozenset(),
    S.PARTLY_FILLED: frozenset({S.PARTLY_FILLED, S.FILLED, S.CANCEL_REQUESTED, S.CANCELLED, S.EXPIRED}),
    S.FILLED: frozenset(),
    S.CANCEL_REQUESTED: frozenset({S.PARTLY_FILLED, S.FILLED, S.CANCELLED, S.EXPIRED}),
    S.CANCELLED: frozenset(),
    S.EXPIRED: frozenset(),
}
"""Exactly the table of the design."""
MACHINE = StateMachine("order", NEXT)
FINAL = frozenset(state for state in S if MACHINE.is_final(state))
AT_BROKER = frozenset({S.SUBMITTING, S.UNKNOWN, S.ACCEPTED, S.PARTLY_FILLED, S.CANCEL_REQUESTED})
"""The broker has it, or may have it."""
_NEVER_THERE = frozenset({S.RISK_REFUSED, S.DECLINED, S.NOT_RECEIVED})


def move(order: SavedOrder, new: S, now: datetime, reason: str = "") -> SavedOrder:
    """One step, only if the table allows it."""
    return replace(order, state=MACHINE.move(order.state, new), updated_at=now, reason=reason or order.reason)


def after(order: SavedOrder, news: BrokerOrder, traded: tuple[Decimal, ...], now: datetime) -> SavedOrder:
    """The order after a message. `traded` is what the saved fills add up to, for each leg."""
    told = {leg.instrument_id: done for leg, done in zip(news.legs, news.filled, strict=True)}
    filled = tuple(
        max(done, sum_of_fills, told.get(leg.instrument_id, Decimal(0)))
        for leg, done, sum_of_fills in zip(order.intent.legs, order.done, traded, strict=True)
    )
    order = replace(
        order, filled=filled, broker_order_id=news.broker_order_id or order.broker_order_id, updated_at=now
    )
    if order.state in FINAL:
        return order  # a late trade is counted, but the order stays ended
    target = _target(order, news.state)
    if target is S.UNKNOWN or target is order.state:
        return order
    if order.state is S.SUBMITTING and target not in NEXT[S.SUBMITTING]:
        order = move(order, S.ACCEPTED, now)  # the trade was faster than the acceptance
    return move(order, target, now, news.reason)


def _target(order: SavedOrder, told: S) -> S:
    legs = order.intent.legs
    if all(done >= leg.quantity for done, leg in zip(order.filled, legs, strict=True)):
        return S.FILLED
    if told is S.REJECTED and order.state not in {S.SUBMITTING, S.UNKNOWN, S.ACCEPTED}:
        return S.CANCELLED  # the broker ended a working order by itself
    if told in {S.CANCELLED, S.REJECTED, S.EXPIRED}:
        return told
    if order.state is S.CANCEL_REQUESTED:
        return S.CANCEL_REQUESTED  # only the end of the order answers a cancel
    if any(order.filled):
        return S.PARTLY_FILLED
    return S.ACCEPTED if order.state is not S.PARTLY_FILLED else S.PARTLY_FILLED


def contradicts(order: SavedOrder, news: BrokerOrder) -> bool:
    """The broker shows life in an order that, for us, never reached it.

    An old 'accepted' after the end of an order is normal: messages can be late.
    """
    if order.state is S.REJECTED:
        return any(news.filled)
    return order.state in _NEVER_THERE and (news.is_open or any(news.filled))
