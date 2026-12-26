from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from quantdesk.core.domain import (
    Bar,
    Fill,
    InvalidRecordError,
    Leg,
    Mode,
    Order,
    OrderIntent,
    OrderState,
    Position,
    Purpose,
    Quote,
    Side,
    Signal,
)

T0 = datetime(2025, 1, 2, 14, 30, tzinfo=UTC)
D = Decimal
BAR = Bar(uuid4(), T0, T0 + timedelta(days=1), T0 + timedelta(days=1), D(10), D(12), D(9), D(11), D(100))
QUOTE = Quote(uuid4(), D("9.9"), D("10.1"), D(5), D(5), T0, T0)
SIGNAL = Signal(uuid4(), uuid4(), D("0.5"), T0, T0 + timedelta(minutes=1), ("trend",))
LEG = Leg(uuid4(), Side.BUY, D(1), opens_position=True)
INTENT = OrderIntent(uuid4(), uuid4(), uuid4(), Mode.PAPER, (LEG,), D(10), Purpose.ENTRY, T0, "trace")
ORDER = Order("qd-1", uuid4(), uuid4(), Mode.PAPER, (LEG,), D(10), OrderState.CREATED, 1, T0, T0)
FILL = Fill("f1", "qd-1", uuid4(), Side.BUY, D(1), D(10), None, T0)
POSITION = Position(uuid4(), uuid4(), D(-2), D(10), T0)


@pytest.mark.parametrize(
    ("record", "change"),
    [
        (BAR, {"high": D(10)}),
        (BAR, {"low": D("10.5")}),
        (BAR, {"volume": D(-1)}),
        (BAR, {"close": 11.0}),
        (BAR, {"close": D("NaN")}),
        (BAR, {"end": T0}),
        (BAR, {"available_at": T0}),
        (BAR, {"start": datetime(2025, 1, 2)}),  # noqa: DTZ001
        (QUOTE, {"bid": 9.9}),
        (QUOTE, {"ask_size": D(-1)}),
        (SIGNAL, {"value": D("1.01")}),
        (SIGNAL, {"value": 0.5}),
        (SIGNAL, {"expires_at": T0}),
        (LEG, {"quantity": D(0)}),
        (LEG, {"quantity": 1.0}),
        (INTENT, {"legs": ()}),
        (INTENT, {"legs": (LEG, LEG)}),
        (INTENT, {"limit_price": 10.0}),
        (INTENT, {"purpose": "gamble"}),
        (INTENT, {"trace_id": ""}),
        (ORDER, {"version": 0}),
        (ORDER, {"client_order_id": ""}),
        (FILL, {"quantity": D(-1)}),
        (FILL, {"fees": 0.1}),
        (FILL, {"broker_fill_id": ""}),
        (POSITION, {"quantity": 2.0}),
    ],
)
def test_bad_records_are_refused(record: Any, change: dict[str, Any]) -> None:
    with pytest.raises(InvalidRecordError):
        replace(record, **change)


def test_records_cannot_be_changed() -> None:
    with pytest.raises(FrozenInstanceError):
        FILL.price = D(1)  # type: ignore[misc]


def test_futures_and_spreads_may_have_a_negative_price() -> None:
    assert replace(INTENT, limit_price=D("-1.25")).limit_price == D("-1.25")
    assert replace(BAR, open=D(-37), high=D(-36), low=D(-40), close=D(-38)).close == D(-38)


def test_missing_values_stay_missing() -> None:
    assert FILL.fees is None
    assert replace(QUOTE, bid=None).middle is None


def test_quote_middle_and_crossed_prices() -> None:
    assert QUOTE.middle == D(10)
    assert not QUOTE.is_crossed
    crossed = replace(QUOTE, bid=D("10.2"))
    assert crossed.is_crossed
    assert crossed.middle is None
