"""Plans are compared on days that they did not know, and always with equal weight."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.errors import ErrorCode
from quantdesk.portfolio_opt.errors import PortfolioPlanError
from quantdesk.portfolio_opt.methods import Array, Limits, Method
from quantdesk.portfolio_opt.models import Item, ItemKind, Material, Plan, Wish
from quantdesk.portfolio_opt.service import FEWEST_DAYS, PlanService, compare, owners_limits

OWNER, KEY = uuid4(), "a-key-of-a-person"
LIMITS = Limits(0.4, 1.0)


def days(count: int) -> tuple[date, ...]:
    return tuple(date(2024, 1, 1) + timedelta(days=number) for number in range(count))


def moves(count: int = 300, items: int = 4, seed: int = 1) -> Array:
    spreads = np.linspace(0.005, 0.02, items)
    found: Array = np.random.default_rng(seed).normal(0.0003, 1, (count, items)) * spreads
    return found


def material(table: Array) -> Material:
    names = tuple("ABCDEFGHIJKL"[: table.shape[1]])
    return Material(names, days(len(table)), table, {name: "hash" for name in names}, ())


def test_equal_weight_is_always_there_and_first() -> None:
    for methods in ((), (Method.HRP,), (Method.EQUAL, Method.HRP), tuple(Method)):
        lines = compare(material(moves()), methods, LIMITS, 0.0)
        assert lines[0].method is Method.EQUAL
        assert [line.method for line in lines[1:]] == [m for m in methods if m is not Method.EQUAL]
        for line in lines:
            assert max(line.weights) <= 0.4 + 1e-9
            assert sum(line.weights) == pytest.approx(1)
            assert sum(line.risk_shares) == pytest.approx(1)


def test_the_past_test_by_hand() -> None:
    """Every day the first one gains 1% and the second nothing. Half of the money is in each."""
    table = np.tile([0.01, 0.0], (200, 1))
    (line,) = compare(material(table), (), Limits(0.5, 1.0), 0.001)
    # Chosen after 100 days. One day later it is bought, and it is made equal again about every month.
    value, first, second, paid, moved = 1.0, 0.0, 0.0, 0.0, 0.0
    for number in range(99):
        if number in {0, 24, 49, 74}:
            total = first + second if number else value
            change = abs(total / 2 - first) + abs(total / 2 - second)
            moved += change / total
            paid += change * 0.001
            first = second = (total - change * 0.001) / 2
        first *= 1.01
    assert line.past.total_return == pytest.approx(first + second - 1, abs=1e-4)
    assert line.turnover == pytest.approx(moved, abs=1e-3)
    assert line.costs == pytest.approx(paid, abs=1e-5)
    assert line.past.days == 99


def test_the_rest_stays_cash() -> None:
    table = np.full((200, 2), 0.01)
    (line,) = compare(material(table), (), Limits(0.1, 1.0), 0.0)
    assert line.weights == pytest.approx((0.1, 0.1))
    assert line.cash == pytest.approx(0.8)
    grown = 1.0
    for held in (24, 25, 25, 25):  # a fifth of the money grows until the next choice
        grown *= 1 + 0.2 * (1.01**held - 1)
    assert line.past.total_return == pytest.approx(grown - 1)


@pytest.mark.parametrize("method", list(Method))
def test_later_days_never_change_earlier_choices(method: Method) -> None:
    table = moves(300)
    changed = table.copy()
    changed[250:] *= 5
    one, two = (compare(material(each), (method,), LIMITS, 0.0)[-1] for each in (table, changed))
    known = [number for number, day in enumerate(one.chosen_on) if day < days(300)[250]]
    assert len(known) >= 4
    assert [one.choices[number] for number in known] == [two.choices[number] for number in known]


def test_a_choice_is_used_only_after_the_next_day() -> None:
    table = moves(300)
    (line,) = compare(material(table), (), LIMITS, 0.0)
    all_days = days(300)
    assert line.chosen_on[0] == all_days[149]
    assert line.past.first_day == all_days[150]  # the value before the first of its days


def test_costs_make_it_worse() -> None:
    free, dear = (compare(material(moves()), (Method.HRP,), LIMITS, rate)[1] for rate in (0.0, 0.01))
    assert (free.past.total_return or 0) > (dear.past.total_return or 0)
    assert free.costs == 0 < dear.costs


def test_the_limits_come_from_the_owner() -> None:
    """A fall of 10% of everything may cost 5%, so only half of the money can be used."""
    assert owners_limits(0.10, 1.0, 0.05) == Limits(0.10, 0.5)
    assert owners_limits(0.10, 0.3, 0.05) == Limits(0.10, 0.3)
    assert owners_limits(0.10, 2.0, 1.0) == Limits(0.10, 1.0)


class Shelf:
    def __init__(self) -> None:
        self.items: dict[UUID, Plan] = {}
        self.keys: dict[tuple[UUID, str], UUID] = {}

    async def find(self, by: UUID, key: str) -> Plan | None:
        return self.items.get(self.keys.get((by, key), uuid4()))

    async def add(self, item: Plan, key: str) -> Plan:
        self.items[self.keys.setdefault((item.asked_by, key), item.id)] = item
        return item

    async def get(self, plan_id: UUID) -> Plan | None:
        return self.items.get(plan_id)

    async def newest(self, limit: int) -> list[Plan]:
        return list(self.items.values())[:limit]


class Prices:
    def __init__(self, table: Array) -> None:
        self.table, self.asked = table, 0

    async def load(self, wish: Wish, now: datetime) -> Material:
        self.asked += 1
        return material(self.table)


def service(table: Array) -> PlanService:
    now = SimulatedClock(datetime(2025, 6, 2, 12, tzinfo=UTC))
    return PlanService(Shelf(), Prices(table), now, Limits(0.10, 0.5))


def wish(count: int = 8, **changes: Any) -> Wish:
    items = tuple(Item(ItemKind.INSTRUMENT, uuid4()) for _ in range(count))
    base: dict[str, Any] = {"items": items, "start": date(2024, 1, 1), "end": date(2024, 12, 1)}
    return Wish(**(base | changes))


async def test_a_plan_is_made_once_and_kept() -> None:
    desk = service(moves(items=8))
    asked = wish()
    plan = await desk.make(asked, by=OWNER, key=KEY)
    assert [line.method for line in plan.lines] == list(Method)
    assert (plan.each, plan.total) == (0.10, 0.5)
    for line in plan.lines:
        assert max(line.weights) <= 0.10 + 1e-9
        assert sum(line.weights) == pytest.approx(0.5)
    assert await desk.make(asked, by=OWNER, key=KEY) == plan
    assert desk.prices.asked == 1  # type: ignore[attr-defined]
    with pytest.raises(PortfolioPlanError, match="already used"):
        await desk.make(wish(), by=OWNER, key=KEY)
    assert await desk.get(plan.id) == plan
    assert await desk.newest() == [plan]
    with pytest.raises(PortfolioPlanError) as missing:
        await desk.get(uuid4())
    assert missing.value.code is ErrorCode.INPUT_NOT_FOUND
    assert any("5 methods" in note for note in plan.notes)


async def test_too_few_items_make_all_methods_equal() -> None:
    plan = await service(moves(items=5)).make(wish(5), by=OWNER, key=KEY)
    assert any("same weights" in note for note in plan.notes)
    assert len({line.weights for line in plan.lines}) == 1
    less = await service(moves(items=5)).make(wish(5, total=0.3), by=OWNER, key=KEY)
    assert not any("same weights" in note for note in less.notes)
    assert len({line.weights for line in less.lines}) > 1


async def test_wrong_wishes_are_refused() -> None:
    desk, one = service(moves(items=8)), Item(ItemKind.INSTRUMENT, uuid4())
    for wrong, text in (
        (wish(1), "between 2 and"),
        (wish(101), "between 2 and"),
        (wish(items=(one, one)), "twice"),
        (wish(end=date(2023, 1, 1)), "ends before"),
        (wish(end=date(2025, 6, 2)), "must be over"),
        (wish(methods=(Method.HRP, Method.HRP)), "twice"),
        (wish(cost_rate=-0.1), "cost"),
        (wish(cost_rate=float("nan")), "cost"),
        (wish(total=0.6), "50%"),
    ):
        with pytest.raises(PortfolioPlanError, match=text):
            await desk.make(wrong, by=OWNER, key=str(uuid4()))
    with pytest.raises(PortfolioPlanError, match=str(FEWEST_DAYS)):
        await service(moves(FEWEST_DAYS - 1, 8)).make(wish(), by=OWNER, key=KEY)
