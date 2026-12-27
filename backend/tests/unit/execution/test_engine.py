"""The whole loop: rules, size, risk, order, fill and ledger. And stops at every bad moment."""

from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

import pytest
from engine_samples import PRICE, Floor, compare, rules
from order_samples import ACCOUNT, ACME, OTHER

from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.core.domain import OrderState as S
from quantdesk.execution.models import Wanted
from quantdesk.execution.service import OrderPlanner, Scene
from quantdesk.orders.service import OrderService
from quantdesk.portfolio.errors import PortfolioError
from quantdesk.strategies.models import Emergency, Stage

ENTRY, EXIT = "entry", "exit"


@pytest.fixture
async def floor() -> AsyncIterator[Floor]:
    made = Floor()
    await made.show(ACME, "100")
    await made.show(OTHER, "50")
    yield await made.ready()  # type: ignore[misc]


async def bought(floor: Floor, **changes: Any) -> None:
    floor.deploy(rules(**changes))
    await floor.minute("106")
    await floor.minute("106")
    assert await floor.states() == [(ENTRY, S.FILLED)]


async def test_enter_hold_and_leave(floor: Floor) -> None:
    floor.deploy(rules())
    (quiet,) = await floor.minute("100")
    assert quiet.orders == ()
    (turn,) = await floor.minute("106")
    (order,) = turn.orders
    # 2% of 100,000 at the ask of 106.01
    assert (order.intent.legs[0].quantity, order.intent.limit_price) == (D(18), D("106.01"))
    assert order.planned_loss == D("106.01") * D("0.05")
    for _ in range(3):
        await floor.minute("106")
    assert floor.held() == {ACME.id: D(18)}
    assert await floor.states() == [(ENTRY, S.FILLED)]
    await floor.minute("94.5")
    await floor.seconds(6, "94.5")
    assert await floor.states() == [(ENTRY, S.FILLED), (EXIT, S.FILLED)]
    assert floor.held() == {}
    assert (await floor.check()).is_clean
    assert floor.watched.ids == {ACME.id}


async def test_the_stop_acts_between_two_bars(floor: Floor) -> None:
    await bought(floor)
    await floor.seconds(6, "101.5")
    assert len(await floor.all()) == 1
    (turn,) = await floor.seconds(6, "100.5")
    assert turn.orders[0].intent.purpose == EXIT
    assert turn.orders[0].intent.limit_price == D("100.49")


async def test_an_exit_with_an_old_price_is_made_again(floor: Floor) -> None:
    await bought(floor)
    await floor.seconds(6, "100")
    await floor.seconds(6, "99")  # below the limit of the exit
    await floor.seconds(6, "98")
    assert await floor.states() == [(ENTRY, S.FILLED), (EXIT, S.ACCEPTED)]
    (turn,) = await floor.seconds(6, "97")
    assert turn.orders[0].intent.limit_price == D("96.99")
    assert await floor.states() == [(ENTRY, S.FILLED), (EXIT, S.CANCELLED), (EXIT, S.ACCEPTED)]


async def test_an_entry_that_is_not_filled_ends(floor: Floor) -> None:
    floor.deploy(rules())
    await floor.minute("106")
    await floor.seconds(30, "108")
    assert await floor.states() == [(ENTRY, S.ACCEPTED)]
    await floor.seconds(30, "108")
    assert await floor.states() == [(ENTRY, S.CANCELLED)]


async def test_no_second_entry_while_the_first_one_works(floor: Floor) -> None:
    floor.deploy(rules())
    floor.market.priced_at = floor.clock.now()
    await floor.minute("106")
    floor.market.priced_at = None
    await floor.seconds(40, "106")
    await floor.seconds(20, "108")  # the order is 20 seconds old, and there is a new bar
    await floor.show(ACME, "108")
    await floor.seconds(6, "108")
    assert await floor.states() == [(ENTRY, S.ACCEPTED)]


async def test_the_second_entry_of_a_turn_knows_about_the_first(
    floor: Floor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its size depends on the money and the room that are left."""
    plan, seen = OrderPlanner.plan, []

    async def spy(self: OrderPlanner, action: Any, scene: Scene) -> Wanted:
        seen.append([leg.instrument_id for order in scene.working for leg in order.left])
        return await plan(self, action, scene)

    monkeypatch.setattr(OrderPlanner, "plan", spy)
    entry, leave = compare(PRICE, ">", 40), compare(PRICE, "<", 1)
    floor.deploy(rules(universe=["ACME", "OTHR"], entry=entry, exit=leave))
    (turn,) = await floor.minute("106")
    first = turn.orders[0].intent.legs[0].instrument_id
    assert seen == [[], [first]]


REDUCE = [
    {
        "id": "half", "mode": "once", "when": compare({"measure": "position_loss_pct"}, ">=", 0.02),
        "action": {"type": "reduce", "fraction": 0.5},
    }
]  # fmt: skip


async def test_an_adjustment_happens_once_also_after_a_restart(floor: Floor) -> None:
    await bought(floor, adjustments=REDUCE)
    for _ in range(3):
        await floor.seconds(6, "103.5")
        floor.wake()
    assert await floor.states() == [(ENTRY, S.FILLED), ("adjustment", S.FILLED)]
    assert floor.held() == {ACME.id: D(9)}


# ---- restarts ----


@pytest.mark.parametrize("moment", ["before the order", "while sending", "after sending"])
async def test_a_stop_at_any_moment_makes_no_second_order(
    floor: Floor, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """The process ends inside a turn. The next one finishes the same step, once."""
    place, submit = OrderService.place, SimulatedBroker.submit

    async def stop(self: Any, *given: Any, **named: Any) -> None:
        if moment == "after sending":
            await place(self, *given, **named)
        raise SystemExit

    async def lost(self: Any, *given: Any) -> None:
        await submit(self, *given)
        raise SystemExit

    floor.deploy(rules())
    with monkeypatch.context() as patch:
        if moment == "while sending":
            patch.setattr(SimulatedBroker, "submit", lost)
        else:
            patch.setattr(OrderService, "place", stop)
        with pytest.raises(SystemExit):
            await floor.minute("106")
    floor.wake()
    for _ in range(6):
        await floor.seconds(6, "106")
        floor.wake()
    assert await floor.states() == [(ENTRY, S.FILLED)]
    assert await floor.at_broker() == 1
    assert floor.held() == {ACME.id: D(18)}


async def test_a_step_that_got_too_old_is_not_finished(floor: Floor, monkeypatch: pytest.MonkeyPatch) -> None:
    async def stop(*_: Any, **__: Any) -> None:
        raise SystemExit

    floor.deploy(rules())
    with monkeypatch.context() as patch:
        patch.setattr(OrderService, "place", stop)
        with pytest.raises(SystemExit):
            await floor.minute("106")
    floor.wake()
    await floor.seconds(61, "100")
    assert await floor.all() == []


async def test_a_paused_strategy_does_not_finish_an_entry(
    floor: Floor, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stop(*_: Any, **__: Any) -> None:
        raise SystemExit

    item = floor.deploy(rules())
    with monkeypatch.context() as patch:
        patch.setattr(OrderService, "place", stop)
        with pytest.raises(SystemExit):
            await floor.minute("106")
    await floor.strategies.set_stage(item, Stage.PAUSED, "me")
    floor.wake()
    await floor.seconds(6, "106")
    assert await floor.all() == []


# ---- when something is missing, the step is not used up ----


async def test_an_entry_waits_for_a_fresh_price(floor: Floor) -> None:
    floor.deploy(rules())
    floor.market.priced_at = floor.clock.now()
    (turn,) = await floor.minute("106")
    assert (turn.orders, "without a fresh price" in turn.notes[-1]) == ((), True)
    floor.market.priced_at = None
    (turn,) = await floor.seconds(6, "106")
    assert len(turn.orders) == 1


async def test_an_entry_waits_for_a_clean_comparison(floor: Floor) -> None:
    floor.deploy(rules())
    await floor.orders.lost(ACCOUNT, "gone")
    (turn,) = await floor.minute("106")  # it is compared again one minute later
    assert len(turn.orders) == 1
    await floor.minute("106")
    await floor.orders.lost(ACCOUNT, "gone")
    floor.deploy(
        rules(universe=["OTHR"], entry=compare(PRICE, ">", 40), exit=compare(PRICE, "<", 1)), version=uuid4()
    )
    (_, turn) = await floor.seconds(6, "106")
    assert turn.orders == ()
    assert "do not agree" in turn.notes[0]
    (_, turn) = await floor.seconds(60, "106")
    assert len(turn.orders) == 1


async def test_nothing_happens_while_the_market_is_closed(floor: Floor) -> None:
    floor.deploy(rules())
    floor.clock.advance(timedelta(hours=8))
    (turn,) = await floor.minute("106")
    assert turn.notes == ("The market is closed.",)


async def test_an_exit_waits_until_the_ledger_knows_the_trade_before(floor: Floor) -> None:
    """If the sale is not in the ledger yet, a second sale would make a short position."""
    await bought(floor)
    await floor.seconds(6, "100")
    await floor.price(ACME, "100")
    floor.books.fail = PortfolioError("away")
    order = (await floor.all())[-1]
    news = await floor.broker.find(order.id)
    assert news is not None
    assert news.state is S.FILLED
    for update in await floor.messages():
        with pytest.raises(PortfolioError):
            await floor.orders.handle(ACCOUNT, update)
    monkey = OrderService.tick
    assert (await floor.orders.get(order.id)).state is S.FILLED
    assert floor.held() == {ACME.id: D(18)}
    try:
        OrderService.tick = _nothing  # type: ignore[method-assign,assignment]
        floor.clock.advance(timedelta(seconds=6))
        (turn,) = await floor.engine.cycle(ACCOUNT)
    finally:
        OrderService.tick = monkey  # type: ignore[method-assign]
    assert turn.orders == ()
    assert len(await floor.all()) == 2
    floor.books.fail = None
    await floor.seconds(6, "100")
    assert floor.held() == {}
    assert (await floor.states()).count((EXIT, S.FILLED)) == 1


async def _nothing(*_: object) -> None:
    return None


# ---- errors ----


async def test_a_refused_order_pauses_the_strategy(floor: Floor, caplog: pytest.LogCaptureFixture) -> None:
    item = floor.deploy(rules())
    floor.broker.faults.refuse = "no"
    await floor.minute("106")
    floor.broker.faults.refuse = ""
    (turn,) = await floor.minute("106")
    found = floor.strategies.items[item]
    assert (found.stage, "An order failed" in found.reason) == (Stage.PAUSED, True)
    assert "execution.strategy_stopped" in caplog.text
    assert turn.orders == ()
    await floor.strategies.set_stage(item, Stage.RUNNING, "looked at it")
    (turn,) = await floor.minute("106")
    assert len(turn.orders) == 1


async def test_exit_and_pause_closes_everything_and_stops(floor: Floor) -> None:
    limits = {"max_entries_per_day": 5, "on_order_error": "exit_and_pause"}
    entry, leave = compare(PRICE, ">", 60), compare(PRICE, "<", 1)
    item = floor.deploy(rules(universe=["ACME", "OTHR"], limits=limits, entry=entry, exit=leave))
    await floor.minute("106")
    await floor.seconds(6, "106")
    assert floor.held() == {ACME.id: D(18)}
    floor.broker.faults.refuse = "no"
    await floor.minute("106", other="61")
    floor.broker.faults.refuse = ""
    (turn,) = await floor.minute("106", other="61")
    assert [order.intent.purpose for order in turn.orders] == [EXIT]
    await floor.minute("106", other="61")
    assert floor.held() == {}
    assert floor.strategies.items[item].stage is Stage.STOPPED
    assert await floor.minute("106", other="61") == []


async def test_an_exit_that_fails_waits_longer_and_tells(
    floor: Floor, caplog: pytest.LogCaptureFixture
) -> None:
    item = floor.deploy(rules())
    await floor.minute("106")
    await floor.minute("106")
    tries = []
    for second in range(0, 200, 5):
        floor.broker.faults.refuse = "no"
        before = len(await floor.all())
        await floor.seconds(5, "94")
        if len(await floor.all()) > before:
            tries.append(second)
    assert tries == [0, 15, 45, 105]
    assert caplog.text.count("execution.cannot_leave") == 2
    assert "could not be closed 3 times" in caplog.text
    assert floor.strategies.items[item].stage is Stage.PAUSED
    floor.broker.faults.refuse = ""
    await floor.minute("94")
    await floor.minute("94")
    assert floor.held() == {}


async def test_one_broken_strategy_does_not_stop_the_other(
    floor: Floor, caplog: pytest.LogCaptureFixture
) -> None:
    broken = uuid4()
    floor.strategies.broken.add(broken)
    floor.deploy(rules(), version=broken)
    floor.deploy(rules())
    (turn,) = await floor.minute("106")
    assert len(turn.orders) == 1
    assert "execution.turn_failed" in caplog.text


async def test_what_risk_refuses_is_said(floor: Floor) -> None:
    floor.deploy(rules())
    floor.safety.reasons = ("Not today.",)
    floor.orders.blocked = _no_reasons  # type: ignore[method-assign,assignment]
    (turn,) = await floor.minute("106")
    assert turn.orders[0].state is S.RISK_REFUSED
    assert any("Not today" in note for note in turn.notes)


async def _no_reasons(_: object) -> tuple[str, ...]:
    return ()


@pytest.mark.parametrize(
    "level", [Emergency.PAUSED, Emergency.CANCELLED, Emergency.FLATTEN, Emergency.LOCKED]
)
async def test_emergency_levels(floor: Floor, level: Emergency) -> None:
    await bought(floor)
    floor.level.now = level
    (turn,) = await floor.minute("94")
    assert len(turn.orders) == (level < Emergency.FLATTEN)


async def test_the_rules_are_checked_every_five_seconds(floor: Floor) -> None:
    floor.deploy(rules())
    assert len(await floor.minute("100")) == 1
    assert await floor.seconds(4, "100") == []
    assert len(await floor.seconds(1, "100")) == 1


async def test_real_prices_are_kept_to_learn_from(floor: Floor) -> None:
    await bought(floor)
    await floor.minute("106")
    ((name, instrument_id, seen, mode, _),) = floor.watched.fills
    assert name.startswith(str(ACCOUNT))
    assert (instrument_id, mode, seen.quantity, seen.market.bid) == (ACME.id, "paper", D(18), D("105.99"))


async def test_the_result_counts_against_the_capital(floor: Floor) -> None:
    """18 shares lose 1.05 each. That is 0.05% of 40,000."""
    everything = compare({"measure": "strategy_loss_pct"}, ">=", 0.0004)
    floor.deploy(
        rules(universal_exit=everything, sizing={"method": "fixed_quantity", "quantity": 18}), capital=40_000
    )
    await floor.minute("106")
    await floor.seconds(6, "106")
    await floor.seconds(6, "105.5")
    assert len(await floor.all()) == 1
    (turn,) = await floor.seconds(6, "105")
    assert [order.intent.purpose for order in turn.orders] == ["universal_exit"]


async def test_two_strategies_share_the_money(floor: Floor) -> None:
    second = uuid4()
    floor.deploy(rules(sizing={"method": "share_of_equity", "share": 0.05}))
    floor.deploy(rules(sizing={"method": "share_of_equity", "share": 0.05}), version=second)
    turns = await floor.minute("106")
    sizes = [order.intent.legs[0].quantity for turn in turns for order in turn.orders]
    assert sizes == [D(47), D(47)]
    await floor.minute("106")
    third = uuid4()
    floor.deploy(rules(sizing={"method": "share_of_equity", "share": 0.05}), version=third)
    (*_, turn) = await floor.minute("106")
    assert turn.orders == ()  # 10% of the account may be in one share
