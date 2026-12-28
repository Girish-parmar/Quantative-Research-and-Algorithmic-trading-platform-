"""Entries in several orders: never more than the whole, never after the end, never beyond the price limit."""

from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from engine_samples import Floor, rules
from hypothesis import given
from hypothesis import strategies as st
from order_samples import ACCOUNT, ACME, NOW, OTHER, intent
from risk_samples import facts, limits, snapshot

from quantdesk.core.domain import Leg, OrderState, Purpose, Side
from quantdesk.execution.algos import (
    begin,
    equal,
    first_units,
    legs_for,
    next_part,
    order_id,
    price_for,
    usual_volume,
)
from quantdesk.execution.errors import NoOrderError
from quantdesk.execution.models import Span, Wanted
from quantdesk.orders.errors import OrderStateError
from quantdesk.orders.models import Part, SavedOrder
from quantdesk.risk.models import Case
from quantdesk.risk.rules.order_rules import LossPerTradeRule, OrderValueRule, VolumeRule
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.models import Emergency, Stage
from quantdesk.strategies.schema import Execution, read

S = OrderState
SECOND = timedelta(seconds=1)
CHASE = Execution(method="limit_chase", max_revisions=3, seconds_between=5)
TWAP = Execution(method="twap", slices=4, duration_minutes=8)
TRANCHES = Execution(method="tranches", slices=3, seconds_between=30)
STEP = UUID(int=5)
CLOSES = NOW + timedelta(hours=6)


def wanted(units: int, limit: str = "100") -> Wanted:
    return Wanted((Leg(ACME.id, Side.BUY, D(units), opens_position=True),), D(limit))


def sent(part: Part, units: int, filled: int, at: datetime, state: S = S.CANCELLED) -> SavedOrder:
    one = replace(intent(units, "100"), intent_id=order_id(part, part.number))
    done = S.FILLED if filled == units and state is S.CANCELLED else state
    return SavedOrder(one, done, at, at, filled=(D(filled),), entry_id=part.of, part=part, sent_at=at)


# ---- the arithmetic ----

METHODS = st.one_of(
    st.builds(
        Execution,
        method=st.just("limit_chase"),
        max_revisions=st.integers(0, 20),
        seconds_between=st.integers(1, 600),
    ),
    st.builds(
        Execution,
        method=st.sampled_from(["twap", "vwap"]),
        slices=st.integers(2, 50),
        duration_minutes=st.integers(1, 390),
    ),
    st.builds(
        Execution, method=st.just("tranches"), slices=st.integers(2, 50), seconds_between=st.integers(1, 600)
    ),
)


@given(METHODS, st.integers(1, 5000), st.data())
def test_the_total_is_never_more_than_the_whole(rule: Execution, units: int, data: st.DataObject) -> None:
    slices = rule.slices or 1
    weights = equal(slices)
    if rule.method == "vwap":
        weights = tuple(
            D(n) for n in data.draw(st.lists(st.integers(1, 99), min_size=slices, max_size=slices))
        )
    part = begin(rule, STEP, wanted(units), NOW, CLOSES)
    count, now = first_units(rule, part, weights), NOW
    orders: list[SavedOrder] = []
    while True:
        assert count > 0
        assert now < part.ends_at
        filled = data.draw(st.one_of(st.just(count), st.integers(0, count)))
        waiting = sent(part, count, 0, now, S.ACCEPTED)
        assert next_part(rule, [*orders, waiting], (), now, weights).units == 0
        orders.append(sent(part, count, filled, now))
        assert (
            next_part(rule, orders, {orders[-1].id}, now, weights).units == 0
        )  # its trades are not known yet
        assert sum(order.units_done for order in orders) <= units
        now += timedelta(seconds=part.lives)
        while not (found := next_part(rule, orders, (), now, weights)).units and not found.over:
            now += timedelta(seconds=data.draw(st.sampled_from([5, 60, 600])))
        if found.over:
            break
        assert found.number > part.number
        part, count = replace(part, number=found.number), found.units
        assert sum(order.units_done for order in orders) + count <= units
    assert len(orders) <= max(rule.max_revisions + 1, slices)
    assert len({order.id for order in orders}) == len(orders)


@pytest.mark.parametrize("rule", [CHASE, TWAP, TRANCHES])
def test_everything_is_bought_if_the_market_gives_it(rule: Execution) -> None:
    part, weights = begin(rule, STEP, wanted(10), NOW, CLOSES), equal(rule.slices or 1)
    count, now, orders = first_units(rule, part, weights), NOW, list[SavedOrder]()
    sizes = []
    for _ in range(400):
        if count:
            orders.append(sent(part, count, count, now))
            sizes.append(count)
        now += 5 * SECOND
        found = next_part(rule, orders, (), now, weights)
        if found.over:
            break
        count = found.units
        part = replace(part, number=found.number or part.number)
    assert sizes == {"limit_chase": [10], "twap": [3, 2, 3, 2], "tranches": [4, 3, 3]}[rule.method]


def test_twap_takes_what_was_missed_into_the_next_part() -> None:
    part = begin(TWAP, STEP, wanted(100), NOW, CLOSES)
    assert (part.ends_at, part.lives) == (NOW + timedelta(minutes=8), 60)
    orders = [sent(part, 25, 5, NOW)]
    assert next_part(TWAP, orders, (), NOW + 119 * SECOND, equal(4)).units == 0
    assert next_part(TWAP, orders, (), NOW + 120 * SECOND, equal(4)).units == 45
    late = next_part(TWAP, orders, (), NOW + 470 * SECOND, equal(4))  # it slept through two parts
    assert (late.number, late.units) == (4, 95)
    assert next_part(TWAP, orders, (), NOW + 480 * SECOND, equal(4)).over


def test_no_part_begins_after_the_close() -> None:
    part = begin(TWAP, STEP, wanted(100), NOW, NOW + 200 * SECOND)
    assert part.ends_at == NOW + 200 * SECOND
    assert next_part(TWAP, [sent(part, 25, 25, NOW)], (), NOW + 200 * SECOND, equal(4)).over


def test_tranches_stop_at_the_first_one_that_is_not_filled() -> None:
    part = begin(TRANCHES, STEP, wanted(9), NOW, CLOSES)
    assert next_part(TRANCHES, [sent(part, 3, 2, NOW)], (), NOW + 60 * SECOND, equal(3)).over
    whole = [sent(part, 3, 3, NOW)]
    assert next_part(TRANCHES, whole, (), NOW + 29 * SECOND, equal(3)).units == 0
    assert next_part(TRANCHES, whole, (), NOW + 30 * SECOND, equal(3)).units == 3


@pytest.mark.parametrize("state", [S.RISK_REFUSED, S.REJECTED, S.NOT_RECEIVED, S.DECLINED])
def test_a_refusal_ends_it(state: S) -> None:
    part = begin(CHASE, STEP, wanted(9), NOW, CLOSES)
    assert next_part(CHASE, [sent(part, 9, 0, NOW, state)], (), NOW + 5 * SECOND, equal(1)).over


def test_several_legs_count_by_the_one_that_is_furthest() -> None:
    legs = (Leg(ACME.id, Side.BUY, D(8), True), Leg(OTHER.id, Side.SELL, D(4), True))
    order = SavedOrder(replace(intent(1), legs=legs), S.CANCELLED, NOW, NOW, filled=(D(1), D(2)))
    assert order.units_done == 2
    assert [leg.quantity for leg in legs_for(legs, 3)] == [6, 3]


# ---- the price ----


def test_the_chase_goes_from_the_middle_to_the_shown_price() -> None:
    market = {ACME.id: facts(ACME, "100", bid=D("99.94"), ask=D("100.06"))}
    for side, prices in ((Side.BUY, ["100.00", "100.02", "100.04", "100.06"]),
                         (Side.SELL, ["100.00", "99.98", "99.96", "99.94"])):  # fmt: skip
        legs = (Leg(ACME.id, side, D(1), opens_position=True),)
        shown = D(prices[-1])
        first = begin(CHASE, STEP, Wanted(legs, shown), NOW, CLOSES)
        found = [price_for(CHASE, replace(first, number=n), legs, shown, market) for n in (1, 2, 3, 4)]
        assert found == [D(price) for price in prices]


@pytest.mark.parametrize(
    ("side", "good", "bad"), [(Side.BUY, "101.00", "101.01"), (Side.SELL, "99.00", "98.99")]
)
def test_no_part_has_a_worse_price_than_the_limit(side: Side, good: str, bad: str) -> None:
    legs = (Leg(ACME.id, side, D(1), opens_position=True),)
    part = begin(TWAP, STEP, Wanted(legs, D(100)), NOW, CLOSES)
    assert price_for(TWAP, part, legs, D(good), {}) == D(good)
    assert price_for(TWAP, part, legs, D(bad), {}) is None


def test_the_net_price_of_a_credit_has_a_limit_too() -> None:
    legs = (Leg(ACME.id, Side.SELL, D(1), True), Leg(OTHER.id, Side.BUY, D(1), True))
    rule = Execution(method="limit_chase", max_revisions=2, price_limit_pct=D("0.05"))
    part = begin(rule, STEP, Wanted(legs, D(-2)), NOW, CLOSES)
    assert part.limit == D("-1.90")
    market = {ACME.id: facts(ACME, "52.05"), OTHER.id: facts(OTHER, "50.00")}
    last = replace(part, number=3)
    assert price_for(rule, last, legs, D("-1.90"), market) == D("-1.90")
    assert price_for(rule, last, legs, D("-1.89"), market) is None
    assert price_for(rule, part, legs, D("-1.95"), market) == D("-2.05")


# ---- the usual volume ----


def day(number: int, volumes: Sequence[int]) -> list[Span]:
    start = NOW - timedelta(days=number)
    half = timedelta(minutes=30)
    return [Span(start + n * half, start + (n + 1) * half, D(v)) for n, v in enumerate(volumes)]


def test_the_parts_follow_the_usual_volume() -> None:
    spans = [span for number in range(1, 7) for span in day(number, [300, 100, 200])]
    assert usual_volume(spans, NOW, 90, 3) == (D(1800), D(600), D(1200))
    assert usual_volume(spans, NOW, 60, 4) == (D(900), D(900), D(300), D(300))
    rule = Execution(method="vwap", slices=3, duration_minutes=90)
    weights = usual_volume(spans, NOW, 90, 3)
    part = begin(rule, STEP, wanted(12), NOW, CLOSES)
    assert first_units(rule, part, weights) == 6
    assert next_part(rule, [sent(part, 6, 6, NOW)], (), NOW + timedelta(minutes=30), weights).units == 2


def test_the_usual_volume_belongs_to_the_clock_of_the_exchange() -> None:
    """In March the clocks change, so the same minute has another time in UTC."""
    spans = [span for number in range(1, 7) for span in day(number, [300, 100, 200])]
    summer = datetime.fromisoformat("2026-03-09T14:00:00+00:00")  # ten o'clock, as on the days before
    assert usual_volume(spans, summer, 90, 3) == (D(1800), D(600), D(1200))


def test_an_unknown_volume_gives_no_order() -> None:
    few = [span for number in range(1, 5) for span in day(number, [300])]
    with pytest.raises(NoOrderError, match="Download more bars"):
        usual_volume(few, NOW, 60, 2)
    quiet = [span for number in range(1, 9) for span in day(number, [0])]
    with pytest.raises(NoOrderError, match="no volume"):
        usual_volume(quiet, NOW, 60, 2)


# ---- the rules of a strategy ----


@pytest.mark.parametrize(
    "wrong",
    [
        {"method": "twap", "slices": 5},
        {"method": "twap", "duration_minutes": 5},
        {"method": "tranches"},
        {"method": "tranches", "slices": 3, "duration_minutes": 5},
        {"method": "limit", "slices": 5},
        {"method": "limit", "price_limit_pct": 0.01},
        {"method": "limit_chase", "price_limit_pct": 0.06},
        {"method": "vwap", "slices": 51, "duration_minutes": 5},
        {"method": "iceberg"},
    ],
)
def test_settings_that_do_not_fit_are_refused(wrong: dict[str, Any]) -> None:
    with pytest.raises(StrategyError):
        read(rules(execution=wrong))


def test_old_strategies_keep_their_text() -> None:
    """Their approval belongs to this text."""
    old = (
        '"execution": {"final_action": "cancel", "max_revisions": 0, "method": "limit", "seconds_between": 5}'
    )
    assert old in read(rules()).to_text()


# ---- the whole loop ----


@pytest.fixture
async def floor() -> AsyncIterator[Floor]:
    made = Floor()
    await made.show(ACME, "100")
    await made.show(OTHER, "50")
    yield await made.ready()  # type: ignore[misc]


def split(**execution: Any) -> dict[str, Any]:
    return rules(execution=execution)


def shape(orders: Sequence[SavedOrder]) -> list[tuple[str, D, S, D]]:
    return [(o.intent.purpose, o.intent.legs[0].quantity, o.state, sum(o.done, D(0))) for o in orders]


async def test_a_chase_through_the_whole_loop(floor: Floor) -> None:
    floor.deploy(split(method="limit_chase", max_revisions=2, seconds_between=5))
    await floor.minute("106")
    for _ in range(4):
        await floor.seconds(6, "106")
    orders = await floor.all()
    prices = [order.intent.limit_price for order in orders]
    assert prices == [D("106.00"), D("106.01")]  # half of the way is less than a cent
    assert floor.held() == {ACME.id: D(18)}
    assert (await floor.check()).is_clean
    for _ in range(4):
        await floor.seconds(6, "106")
    assert len(await floor.all()) == len(orders)


async def test_twap_with_a_restart_after_each_part(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=6))
    await floor.minute("106")
    for _ in range(8):
        floor.wake()
        await floor.minute("106")
        await floor.seconds(6, "106")
    assert shape(await floor.all()) == [(Purpose.ENTRY, D(6), S.FILLED, D(6))] * 3
    assert floor.held() == {ACME.id: D(18)}
    assert (await floor.check()).is_clean


async def test_a_thin_market_leaves_the_rest_unbought(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=6))
    await floor.minute("106", size=1)
    for _ in range(9):
        await floor.minute("106", size=1)
    assert D(0) < floor.held()[ACME.id] < 18
    assert sum((order.done[0] for order in await floor.all() if order.done), D(0)) == floor.held()[ACME.id]
    before = len(await floor.all())
    for _ in range(3):
        await floor.minute("106")
    assert len(await floor.all()) == before


async def test_a_price_beyond_the_limit_waits(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=6))
    await floor.minute("106")
    await floor.seconds(1, "106")
    for _ in range(3):
        await floor.minute("107.20")
    assert len(await floor.all()) == 1
    for _ in range(6):
        await floor.minute("106")
    assert len(await floor.all()) == 2  # the last part takes the rest that was missed
    assert floor.held() == {ACME.id: D(18)}


async def test_the_stop_ends_an_entry_that_is_not_finished(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=60))
    await floor.minute("106")
    await floor.minute("106")
    assert floor.held() == {ACME.id: D(6)}
    for _ in range(45):
        await floor.minute("100")
    assert shape(await floor.all()) == [
        (Purpose.ENTRY, D(6), S.FILLED, D(6)), (Purpose.EXIT, D(6), S.FILLED, D(6)),
    ]  # fmt: skip
    assert floor.held() == {}


async def test_a_stop_and_the_next_part_at_the_same_moment(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=60))
    for _ in range(20):
        await floor.minute("106")
    assert len(await floor.all()) == 1
    await floor.minute("100")
    assert [order.intent.purpose for order in await floor.all()] == [Purpose.ENTRY, Purpose.EXIT]


async def test_no_second_entry_begins_between_two_parts(floor: Floor) -> None:
    floor.deploy(split(method="twap", slices=3, duration_minutes=30))
    await floor.minute("106")
    for _ in range(35):
        await floor.minute("106.50", size=0)
    orders = await floor.all()
    in_time = [o for o in orders if o.created_at < orders[0].created_at + timedelta(minutes=30)]
    assert [o.state for o in in_time] == [S.CANCELLED] * 3
    assert len({o.entry_id for o in in_time}) == 1


@pytest.mark.parametrize(
    ("rule", "changes", "quantity"),
    [
        (OrderValueRule, {}, 40),
        (LossPerTradeRule, {"planned_loss": D(20)}, 40),
        (VolumeRule, {}, 40),
    ],
)
def test_a_part_is_judged_like_the_whole(rule: Any, changes: dict[str, Any], quantity: int) -> None:
    """40 are allowed, and 4 are allowed as a part of 40. As a part of 80 only half of that is."""
    order, _ = limits()
    market = facts(ACME, "100", daily_volume=D(5000))
    for units, whole, allowed in ((40, 1, True), (4, 10, True), (4, 20, False)):
        case = Case(intent(units, "100"), snapshot(market, whole=D(whole), **changes))
        assert rule(order).fits(case, units) == allowed


async def test_nothing_is_added_in_an_emergency_or_a_pause(floor: Floor) -> None:
    item = floor.deploy(split(method="twap", slices=3, duration_minutes=6))
    await floor.minute("106")
    floor.level.now = Emergency.PAUSED
    for _ in range(3):
        await floor.minute("106")
    assert len(await floor.all()) == 1
    floor.level.now = Emergency.NONE
    await floor.strategies.set_stage(item, Stage.PAUSED, "a person")
    for _ in range(9):
        await floor.minute("106")
    assert len(await floor.all()) == 1


async def test_vwap_needs_a_history_and_then_follows_it(floor: Floor) -> None:
    floor.deploy(split(method="vwap", slices=2, duration_minutes=60))
    (turn,) = await floor.minute("106")
    assert (turn.orders, "usual volume" in turn.notes[-1]) == ((), True)
    floor.market.volumes = [span for number in range(1, 7) for span in day(number, [200, 100, 100])]
    for _ in range(40):
        await floor.minute("106")
    orders = shape(await floor.all())
    assert [quantity for _, quantity, _, _ in orders] == [D(12), D(6)]
    assert floor.held() == {ACME.id: D(18)}


async def test_the_limits_of_risk_count_for_the_whole_entry(floor: Floor) -> None:
    """Without that, a large entry could pass in small parts."""
    part = Part(uuid4(), 1, 100, D(110), floor.clock.now(), floor.clock.now() + timedelta(hours=1), 60)
    await floor.price(ACME, "106")
    one = replace(intent(20, "106"), intent_id=part.of)
    alone = await floor.orders.place(replace(one, intent_id=uuid4()), planned_loss=D(1))
    assert alone.intent.legs[0].quantity == 20
    await floor.orders.cancel(alone.id)
    floor.clock.advance(timedelta(seconds=10))
    await floor.price(ACME, "106")
    whole = await floor.orders.place(one, entry_id=part.of, planned_loss=D(1), part=part)
    assert whole.intent.legs[0].quantity < 20, whole.reason


async def test_the_order_service_has_its_own_guard(floor: Floor) -> None:
    now = floor.clock.now()
    part = Part(uuid4(), 1, 10, D(110), now, now + timedelta(minutes=10), 60)
    await floor.price(ACME, "106")

    async def place(quantity: int, number: int, **changes: Any) -> SavedOrder:
        mine = replace(part, number=number, **changes)
        one = replace(
            intent(quantity, "106.01"), intent_id=order_id(part, number), created_at=floor.clock.now()
        )
        return await floor.orders.place(one, entry_id=part.of, planned_loss=D(1), part=mine)

    first = await place(6, 1)
    assert first.state is S.ACCEPTED, first.reason
    with pytest.raises(OrderStateError, match="has not ended"):
        await place(4, 2)
    await floor.price(ACME, "106")
    await floor.hear()
    with pytest.raises(OrderStateError, match="more than the whole"):
        await place(5, 2)
    with pytest.raises(OrderStateError, match="another entry"):
        await place(4, 2, units=11)
    floor.clock.advance(timedelta(seconds=10))
    await floor.price(ACME, "106")
    assert (await place(4, 2)).state is S.ACCEPTED
    await floor.price(ACME, "106")
    await floor.hear()
    floor.clock.advance(timedelta(minutes=10))
    with pytest.raises(OrderStateError, match="is over"):
        await place(1, 3, units=10)
    assert len(await floor.store.of_entry(ACCOUNT, part.of)) == 2


async def test_the_parts_of_the_last_entry_of_a_day_go_on(floor: Floor) -> None:
    async def buy(quantity: int, **more: Any) -> SavedOrder:
        floor.clock.advance(timedelta(seconds=20))
        await floor.price(ACME, "100")
        one = replace(intent(quantity, "100.01"), intent_id=more.pop("name", None) or uuid4())
        found = await floor.orders.place(one, planned_loss=D(1), **more)
        await floor.price(ACME, "100")
        await floor.hear()
        return found

    for _ in range(4):
        assert (await buy(1)).state is S.ACCEPTED
    now = floor.clock.now()
    part = Part(uuid4(), 1, 2, D(110), now, now + timedelta(minutes=10), 60)
    for number in (1, 2):
        mine = replace(part, number=number)
        found = await buy(1, name=order_id(part, number), entry_id=part.of, part=mine)
        assert found.state is S.ACCEPTED, found.reason
    assert "opened enough positions" in (await buy(1)).reason


async def test_one_entry_in_parts_counts_once_for_the_day(floor: Floor) -> None:
    floor.deploy(split(method="tranches", slices=9, seconds_between=5))
    await floor.minute("106")
    for _ in range(14):
        await floor.minute("106")
    assert len(await floor.all()) == 9  # more than the five entries that are allowed on one day
    assert floor.held() == {ACME.id: D(18)}
