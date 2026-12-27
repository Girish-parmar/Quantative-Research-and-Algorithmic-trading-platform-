"""Which legs, how many and at which price: shares, futures, options, rolls and assignments."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from engine_samples import compare, rules
from order_samples import Market, intent
from risk_samples import ACCOUNT, BUY, NOW, SELL, STRATEGY, facts, future, leg, limits, option, share

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Leg, Mode, OrderState
from quantdesk.execution.errors import NoOrderError
from quantdesk.execution.models import Held, Trades, Wanted
from quantdesk.execution.service import OrderPlanner, Scene, limit_price, past_trades
from quantdesk.instruments.models import Instrument, Right
from quantdesk.orders.models import SavedOrder
from quantdesk.portfolio.models import AccountValue, HeldValue, Holder
from quantdesk.sizing.service import SizingService, read_method
from quantdesk.strategies.models import (
    Action,
    ChosenContract,
    Deployment,
    Ready,
    ReadyAdjustment,
    ReadySet,
    Stage,
    Step,
    StepKind,
)
from quantdesk.strategies.schema import read

ACME = share()
LOW, HIGH, NEXT = option(Right.PUT, 90, ACME), option(Right.PUT, 95, ACME), option(Right.PUT, 85, ACME)
FUTURE = future()
KNOWN = {
    item.id: facts(item, price, daily_volume=D(volume))
    for item, price, volume in (
        (ACME, "100", 10**6), (LOW, "1.00", 10**5), (HIGH, "2.50", 10**5), (NEXT, "0.40", 10**5),
        (FUTURE, "500", 10**6),
    )
}  # fmt: skip
ENTRY = uuid4()


def scene(document: dict[str, Any] | None = None, *held: Held, **changes: Any) -> Scene:
    found = read(document or rules())
    sets = tuple(
        ReadySet(
            rule,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            tuple(ReadyAdjustment(item, None) for item in rule.adjustments),  # type: ignore[arg-type]
            read_method(rule.sizing),
        )
        for rule in found.sets
    )
    values: dict[str, Any] = {"equity": D(100_000), "cash": D(100_000), "held": ()} | {
        name: changes.pop(name) for name in ("equity", "cash", "held") if name in changes
    }
    zero: dict[str, Any] = dict.fromkeys(
        ("open_profit", "closed_profit", "fees", "dividends", "interest", "corrections", "deposits"), D(0)
    )
    value = AccountValue(ACCOUNT, NOW, fills_without_fees=0, greeks={}, **values, **zero)
    item = Deployment(
        uuid4(), STRATEGY, ACCOUNT, Mode.PAPER, D(100_000), {}, Stage.RUNNING, "", ACCOUNT, NOW, NOW
    )
    parts: dict[str, Any] = {
        "as_of": NOW, "item": item, "ready": Ready(found, (ACME.id,), {}, sets, None), "value": value,
        "working": (), "trades": Trades(held), "facts": KNOWN,
    }  # fmt: skip
    return Scene(**(parts | changes))


def do(kind: StepKind = StepKind.ENTRY, *contracts: ChosenContract, adjustment: str = "") -> Action:
    entry = None if kind is StepKind.ENTRY else ENTRY
    return Action(uuid4(), Step(kind, "main", ACME.id, entry, adjustment, "test"), NOW, contracts)


def contract(item: Instrument, side: Any, ratio: int = 1) -> ChosenContract:
    return ChosenContract(item.id, side, ratio, D(1), D(1), D("0.3"))


def holding(**quantities: int) -> Held:
    names = {"acme": ACME, "low": LOW, "high": HIGH, "future": FUTURE}
    return Held(ENTRY, NOW, {names[n].id: D(q) for n, q in quantities.items()}, D(-1000), D(1000))


class _Volatile(Market):
    async def daily_volatility(self, instrument_id: UUID, as_of: datetime) -> D | None:
        return D("0.02") if instrument_id == ACME.id else None


async def plan(action: Action, where: Scene) -> Wanted:
    order, risk = limits()
    planner = OrderPlanner(SizingService(), _Volatile(SimulatedClock(NOW)), order, risk)
    return await planner.plan(action, where)


def sized(method: str, **values: float) -> dict[str, Any]:
    return rules(sizing={"method": method, **values})


def count(found: Wanted) -> D:
    return found.legs[0].quantity


OPTION = {"kind": "option", "right": "put", "days_to_expiry": {"min": 25, "max": 60}, "delta": 0.3}
SPREAD = rules(
    legs=[OPTION | {"side": "sell"}, OPTION | {"side": "buy", "delta": 0.2}],
    sizing={"method": "share_of_equity", "share": 0.02},
)


# ---- prices ----


@pytest.mark.parametrize(
    ("legs", "price"),
    [
        ((leg(ACME, BUY, 3),), "100.01"),
        ((leg(ACME, SELL, 3),), "99.99"),
        ((leg(FUTURE, BUY, 1),), "500.25"),  # rounded to its tick, in the bad direction
        ((leg(FUTURE, SELL, 1),), "499.75"),
        ((leg(HIGH, SELL, 2), leg(LOW, BUY, 2)), "-1.48"),  # sold at 2.49, bought at 1.01
        ((leg(HIGH, BUY, 2), leg(LOW, SELL, 2)), "1.52"),
        ((leg(HIGH, SELL, 2), leg(LOW, BUY, 4)), "-0.47"),
    ],
)
def test_the_limit_is_the_worst_price_that_is_shown(legs: tuple[Leg, ...], price: str) -> None:
    assert limit_price(legs, KNOWN) == D(price)


def test_the_limit_leaves_room_for_the_size_and_more_when_leaving() -> None:
    known = {ACME.id: facts(ACME, "100", room=D("0.002"))}
    out = replace(leg(ACME, SELL, 1), opens_position=False)
    assert limit_price((leg(ACME, BUY, 1),), known) == D("100.22")  # 100.01 and 0.2%, rounded up
    assert limit_price((leg(ACME, SELL, 1),), known) == D("99.79")
    assert limit_price((out,), known) == D("99.59")


def test_without_a_price_there_is_no_order() -> None:
    for known in ({}, {ACME.id: facts(ACME, "1", ask=None)}):
        with pytest.raises(NoOrderError, match="no price"):
            limit_price((leg(ACME, BUY, 1),), known)


# ---- sizes ----


@pytest.mark.parametrize(
    ("document", "changes", "quantity"),
    [
        (sized("fixed_quantity", quantity=7), {}, 7),
        (sized("fixed_amount", amount=1000), {}, 9),
        (sized("share_of_equity", share=0.5), {}, 49),  # the limit for one order is 5%
        (sized("share_of_equity", share=0.5), {"cash": D(250)}, 2),
        (sized("share_of_equity", share=0.02), {"equity": D(50_000)}, 9),
        (sized("share_of_equity", share=0.02), {"equity": D(500_000)}, 19),  # its capital is 100,000
        (sized("risk_per_trade", risk=0.001), {}, 19),  # 100 at risk, 5.0005 for each share
        (sized("volatility_target", target=0.01), {}, 31),  # 2% a day is 31.7% a year
    ],
)
async def test_the_size_of_an_entry(document: dict[str, Any], changes: dict[str, Any], quantity: int) -> None:
    found = await plan(do(), scene(document, **changes))
    assert (count(found), found.limit_price) == (D(quantity), D("100.01"))
    assert found.planned_loss == D("100.01") * D("0.05")
    assert found.legs[0].opens_position


async def test_money_and_room_that_working_orders_need() -> None:
    order = SavedOrder(intent(90, "100", share_item()), OrderState.ACCEPTED, NOW, NOW)
    full = sized("share_of_equity", share=0.5)
    assert count(await plan(do(), scene(full, working=(order,)))) == 9  # 10% may be in one share
    spent = scene(sized("fixed_quantity", quantity=20), working=(order,), cash=D(9_500))
    assert count(await plan(do(), spent)) == 4
    unknown = SavedOrder(intent(1, "1"), OrderState.ACCEPTED, NOW, NOW)
    with pytest.raises(NoOrderError, match="free cash"):
        await plan(do(), scene(full, working=(unknown,)))


def share_item() -> Instrument:
    return ACME


async def test_what_is_held_already_counts() -> None:
    held = HeldValue(Holder(ACME.id), "ACME", D(-95), D(0), D(0), None, None, None, None)
    options = replace(held, holder=Holder(LOW.id), quantity=D(2))
    assert count(await plan(do(), scene(sized("share_of_equity", share=0.5), held=(held, options)))) == 2
    for lost in (replace(held, holder=Holder(uuid4())),):
        with pytest.raises(NoOrderError, match="already held"):
            await plan(do(), scene(held=(lost,)))


async def test_a_short_entry_and_a_size_of_zero() -> None:
    found = await plan(do(), scene(rules(legs=[{"kind": "share", "side": "sell"}])))
    assert (found.legs[0].side, found.limit_price) == (SELL, D("99.99"))
    with pytest.raises(NoOrderError, match="less than one"):
        await plan(do(), scene(sized("fixed_amount", amount=50)))
    with pytest.raises(NoOrderError, match="equity"):
        await plan(do(), scene(equity=None))


def test_past_trades_need_wins_and_losses() -> None:
    many = [D(20), D(-10), D(0)] * 10
    found = past_trades(many)
    assert found is not None
    assert (found.count, round(found.win_rate, 4), found.payoff) == (30, D("0.3333"), D(4))
    for useless in (many[:-1], [D(1)] * 30, [D(-1)] * 30, [D(1)] * 20 + [D(0)] * 20):
        assert past_trades(useless) is None


# ---- options ----


async def test_a_spread_is_sized_by_what_it_can_lose() -> None:
    """Sold at 95, bought at 90, for 1.48. It can lose 3.52 for each share, so 352 for each spread."""
    action = do(StepKind.ENTRY, contract(HIGH, SELL), contract(LOW, BUY))
    found = await plan(action, scene(SPREAD))
    assert [(item.instrument_id, item.side, item.quantity) for item in found.legs] == [
        (HIGH.id, SELL, D(5)), (LOW.id, BUY, D(5)),
    ]  # fmt: skip
    assert (found.limit_price, found.planned_loss) == (D("-1.48"), None)


async def test_a_loss_without_an_end_is_not_sized() -> None:
    call = option(Right.CALL, 110, ACME)
    where = scene(SPREAD, facts=KNOWN | {call.id: facts(call, "1.00")})
    with pytest.raises(NoOrderError, match="price is missing"):
        await plan(do(StepKind.ENTRY, contract(call, SELL)), where)
    with pytest.raises(NoOrderError, match="No option"):
        await plan(do(), scene(rules(legs=[OPTION | {"side": "buy"}])))


async def test_options_need_a_volume_and_have_no_volatility_target() -> None:
    action = do(StepKind.ENTRY, contract(LOW, BUY))
    unknown = KNOWN | {LOW.id: facts(LOW, "1.00", daily_volume=None)}
    with pytest.raises(NoOrderError, match="volume"):
        await plan(action, scene(SPREAD, facts=unknown))
    document = SPREAD | {
        "sets": [SPREAD["sets"][0] | {"sizing": {"method": "volatility_target", "target": 0.1}}]
    }
    with pytest.raises(NoOrderError, match="volatility"):
        await plan(action, scene(document))
    double = await plan(do(StepKind.ENTRY, contract(LOW, BUY, 2)), scene(SPREAD))
    assert (count(double), double.limit_price) == (D(18), D("1.01"))


# ---- leaving ----


@pytest.mark.parametrize("kind", [StepKind.EXIT, StepKind.UNIVERSAL_EXIT])
async def test_leaving_turns_everything_around(kind: StepKind) -> None:
    found = await plan(do(kind), scene(SPREAD, holding(high=-3, low=3)))
    assert {(item.instrument_id, item.side, item.quantity) for item in found.legs} == {
        (HIGH.id, BUY, D(3)), (LOW.id, SELL, D(3)),
    }  # fmt: skip
    assert not any(item.opens_position for item in found.legs)
    assert found.limit_price == D("1.52")


async def test_shares_from_an_assignment_leave_in_their_own_order() -> None:
    long = await plan(do(StepKind.EXIT), scene(SPREAD, holding(acme=100, low=1)))
    assert len({item.instrument_id for item in long.legs}) == 1
    short = await plan(do(StepKind.EXIT), scene(SPREAD, holding(acme=-100, low=1)))
    assert [(item.instrument_id, item.side) for item in short.legs] == [(ACME.id, BUY)]


async def test_what_is_gone_cannot_be_closed() -> None:
    with pytest.raises(NoOrderError, match="does not exist"):
        await plan(do(StepKind.EXIT), scene())
    with pytest.raises(NoOrderError, match="no price"):
        await plan(do(StepKind.EXIT), scene(None, holding(acme=1), facts={}))


# ---- adjustments ----


def adjusted(kind: str, base: dict[str, Any] | None = None, **values: Any) -> dict[str, Any]:
    document = base or rules()
    rule = {
        "id": "fix", "mode": "once", "when": compare({"measure": "position_loss_pct"}, ">", 0),
        "action": {"type": kind, **values},
    }  # fmt: skip
    return document | {"sets": [document["sets"][0] | {"adjustments": [rule]}]}


FIX = StepKind.ADJUSTMENT


@pytest.mark.parametrize(
    ("held", "fraction", "closed"), [(10, 0.5, 5), (9, 0.5, 5), (1, 0.5, 1), (-10, 0.2, 2)]
)
async def test_reducing_is_rounded_up(held: int, fraction: float, closed: int) -> None:
    found = await plan(
        do(FIX, adjustment="fix"), scene(adjusted("reduce", fraction=fraction), holding(acme=held))
    )
    assert found.legs == (leg(ACME, SELL if held > 0 else BUY, closed, opens=False),)


async def test_reducing_keeps_the_shape_of_a_spread() -> None:
    where = scene(adjusted("reduce", SPREAD, fraction=0.5), holding(high=-3, low=6))
    found = await plan(do(FIX, adjustment="fix"), where)
    assert {(item.instrument_id, item.quantity) for item in found.legs} == {(HIGH.id, D(2)), (LOW.id, D(4))}


async def test_adding() -> None:
    found = await plan(do(FIX, adjustment="fix"), scene(adjusted("add", fraction=0.5), holding(acme=9)))
    assert (found.legs, found.limit_price) == ((leg(ACME, BUY, 4),), D("100.01"))
    assert found.planned_loss == D("100.01") * D("0.05")
    with pytest.raises(NoOrderError, match="smaller than one"):
        await plan(do(FIX, adjustment="fix"), scene(adjusted("add", fraction=0.5), holding(acme=1)))


async def test_rolling_is_one_order() -> None:
    where = scene(adjusted("roll", SPREAD), holding(high=-2, low=2))
    action = do(FIX, contract(LOW, SELL), contract(NEXT, BUY), adjustment="fix")
    found = await plan(action, where)
    assert {(item.instrument_id, item.side, item.quantity) for item in found.legs} == {
        (HIGH.id, BUY, D(2)), (LOW.id, SELL, D(4)), (NEXT.id, BUY, D(2)),
    }  # fmt: skip
    same = do(FIX, contract(HIGH, SELL), contract(LOW, BUY), adjustment="fix")
    with pytest.raises(NoOrderError, match="same options"):
        await plan(same, where)
    with pytest.raises(NoOrderError, match="No option"):
        await plan(do(FIX, adjustment="fix"), where)
    more = [option(Right.PUT, strike, ACME) for strike in (70, 75, 80)]
    with pytest.raises(NoOrderError, match="more than 4 legs"):
        await plan(do(FIX, *(contract(item, BUY) for item in more), adjustment="fix"), where)
