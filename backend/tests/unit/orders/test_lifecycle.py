"""The state table, and what late, repeated and reversed messages do."""

import itertools
import re
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from order_samples import ACME, NOW, OTHER, intent

from quantdesk.brokers.models import BrokerOrder
from quantdesk.core.domain import Leg, OrderIntent, Side
from quantdesk.core.domain import OrderState as S
from quantdesk.core.state_machine import ForbiddenTransitionError
from quantdesk.orders.lifecycle import FINAL, NEXT, after, contradicts, move
from quantdesk.orders.models import SavedOrder

DESIGN = Path(__file__).resolve().parents[4] / "docs/LOW_LEVEL_DESIGN.md"
LATER = NOW + timedelta(seconds=1)


def order(state: S, filled: int = 0, wanted: OrderIntent | None = None) -> SavedOrder:
    return SavedOrder(wanted or intent(10), state, NOW, NOW, filled=(D(filled),) if filled else ())


def news(state: S, filled: int = 0, reason: str = "") -> BrokerOrder:
    leg = Leg(ACME.id, Side.BUY, D(10), opens_position=True)
    return BrokerOrder("id", "b-1", (leg,), D(100), state, (D(filled),), NOW, reason)


def told(saved: SavedOrder, state: S, filled: int = 0, traded: int = 0) -> SavedOrder:
    return after(saved, news(state, filled), (D(traded),), LATER)


def test_the_table_is_the_one_of_the_design() -> None:
    text = DESIGN.read_text().split("## 4. Order states")[1].split("```")[1]
    found: dict[S, set[S]] = {state: set() for state in S}
    for line in filter(None, map(str.strip, text.splitlines())):
        groups = [[S(name.lower()) for name in re.findall("[A-Z_]+", part)] for part in line.split("->")]
        for sources, targets in itertools.pairwise(groups):
            for source in sources:
                found[source] |= set(targets)
    assert found == NEXT


@pytest.mark.parametrize("final", sorted(FINAL))
def test_nothing_follows_the_end(final: S) -> None:
    for state in S:
        with pytest.raises(ForbiddenTransitionError):
            move(order(final), state, NOW)
    assert told(order(final), S.ACCEPTED).state is final


@pytest.mark.parametrize(
    ("before", "message", "result"),
    [
        ((S.SUBMITTING, 0), (S.ACCEPTED, 0), S.ACCEPTED),
        ((S.SUBMITTING, 0), (S.PARTLY_FILLED, 4), S.PARTLY_FILLED),
        ((S.SUBMITTING, 0), (S.FILLED, 10), S.FILLED),
        ((S.SUBMITTING, 0), (S.REJECTED, 0), S.REJECTED),
        ((S.SUBMITTING, 0), (S.CANCELLED, 0), S.CANCELLED),
        ((S.UNKNOWN, 0), (S.ACCEPTED, 0), S.ACCEPTED),
        ((S.UNKNOWN, 0), (S.CANCELLED, 3), S.CANCELLED),
        ((S.ACCEPTED, 0), (S.REJECTED, 0), S.REJECTED),
        ((S.PARTLY_FILLED, 4), (S.ACCEPTED, 0), S.PARTLY_FILLED),
        ((S.PARTLY_FILLED, 4), (S.REJECTED, 4), S.CANCELLED),
        ((S.PARTLY_FILLED, 4), (S.EXPIRED, 4), S.EXPIRED),
        ((S.CANCEL_REQUESTED, 0), (S.ACCEPTED, 0), S.CANCEL_REQUESTED),
        ((S.CANCEL_REQUESTED, 0), (S.PARTLY_FILLED, 4), S.CANCEL_REQUESTED),
        ((S.CANCEL_REQUESTED, 0), (S.FILLED, 10), S.FILLED),
        ((S.CANCEL_REQUESTED, 0), (S.CANCELLED, 0), S.CANCELLED),
        ((S.CANCEL_REQUESTED, 0), (S.REJECTED, 0), S.CANCELLED),
    ],
)
def test_one_message(before: tuple[S, int], message: tuple[S, int], result: S) -> None:
    changed = told(order(*before), *message)
    assert changed.state is result
    assert changed.done == (D(max(before[1], message[1])),)
    assert changed.broker_order_id == "b-1"


def test_the_saved_trades_count_even_if_the_message_does_not_know_them() -> None:
    assert told(order(S.ACCEPTED), S.ACCEPTED, 0, traded=10).state is S.FILLED
    late = told(order(S.CANCELLED), S.CANCELLED, 0, traded=3)
    assert (late.state, late.done) == (S.CANCELLED, (D(3),))


def test_the_reason_of_the_broker_is_kept() -> None:
    refused = after(order(S.SUBMITTING), news(S.REJECTED, reason="no money"), (D(0),), LATER)
    assert (refused.reason, refused.updated_at) == ("no money", LATER)


def test_legs_are_matched_by_instrument() -> None:
    legs = (Leg(ACME.id, Side.BUY, D(2), True), Leg(OTHER.id, Side.SELL, D(4), True))
    saved = SavedOrder(intent(1, legs=legs), S.ACCEPTED, NOW, NOW)
    turned = BrokerOrder("id", "b", legs[::-1], D(1), S.PARTLY_FILLED, (D(4), D(1)), NOW)
    changed = after(saved, turned, (D(0), D(0)), NOW)
    assert (changed.state, changed.done) == (S.PARTLY_FILLED, (D(1), D(4)))
    assert [(leg.instrument_id, leg.quantity) for leg in changed.left] == [(ACME.id, D(1))]


@pytest.mark.parametrize(
    ("state", "message", "filled", "wrong"),
    [
        (S.NOT_RECEIVED, S.ACCEPTED, 0, True),
        (S.NOT_RECEIVED, S.CANCELLED, 0, False),
        (S.NOT_RECEIVED, S.CANCELLED, 2, True),
        (S.RISK_REFUSED, S.ACCEPTED, 0, True),
        (S.DECLINED, S.FILLED, 10, True),
        (S.REJECTED, S.ACCEPTED, 0, False),
        (S.REJECTED, S.PARTLY_FILLED, 1, True),
        (S.FILLED, S.ACCEPTED, 0, False),
        (S.CANCELLED, S.PARTLY_FILLED, 1, False),
        (S.ACCEPTED, S.FILLED, 10, False),
    ],
)
def test_life_in_an_order_that_never_reached_the_broker(
    state: S, message: S, filled: int, wrong: bool
) -> None:
    assert contradicts(order(state), news(message, filled)) is wrong


STORY = [(S.ACCEPTED, 0), (S.PARTLY_FILLED, 3), (S.PARTLY_FILLED, 7), (S.FILLED, 10)]


@given(st.permutations(STORY), st.lists(st.sampled_from(STORY), max_size=4))
def test_the_order_of_messages_does_not_matter(
    messages: list[tuple[S, int]], repeated: list[tuple[S, int]]
) -> None:
    saved = order(S.SUBMITTING)
    for message in [*repeated, *messages]:
        before, saved = saved, told(saved, *message)
        assert saved.done >= before.done
    assert (saved.state, saved.done) == (S.FILLED, (D(10),))
