"""Orders from the wish to the ledger, with lost answers, repeated messages and stops in the middle."""

import ast
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from order_samples import ACCOUNT, ACME, MINUTE, OTHER, Desk, intent

import quantdesk
from quantdesk.brokers.adapters.simulated import ShownPrice, SimulatedBroker
from quantdesk.brokers.errors import BrokerDownError, BrokerLoginError
from quantdesk.brokers.models import BrokerPosition
from quantdesk.core.domain import Mode, Purpose
from quantdesk.core.domain import OrderState as S
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.orders.errors import DuplicateOrderError, OrderStateError
from quantdesk.orders.models import Message, Problem, SavedOrder
from quantdesk.orders.service import AccountSnapshot
from quantdesk.portfolio.errors import LedgerMismatchError, PortfolioError
from quantdesk.portfolio.models import SavedValue
from quantdesk.risk.errors import RiskRefusedError

SECOND = timedelta(seconds=1)


@pytest.fixture
async def desk() -> AsyncIterator[Desk]:
    yield await Desk().ready()


# ---- the normal way ----


async def test_an_order_from_the_wish_to_the_ledger(desk: Desk) -> None:
    order = await desk.buy(10)
    assert (order.state, order.broker_order_id != "", order.sent_at) == (S.ACCEPTED, True, desk.clock.now())
    await desk.price(ACME, "100")
    await desk.hear()
    order = await desk.orders.get(order.id)
    assert (order.state, order.done) == (S.FILLED, (D(10),))
    assert desk.held() == {ACME.id: D(10)}
    story = [event.state for event in await desk.orders.story(order.id) if not event.from_broker]
    assert sorted(story) == sorted([S.CREATED, S.APPROVED, S.SUBMITTING, S.ACCEPTED, S.FILLED])
    (trade,) = [change for name, change in desk.books.done.items() if name.startswith("fill/")]
    assert (trade.details.trace_id, trade.details.purpose, trade.details.order_id) == (
        "trace",
        "entry",
        order.id,
    )
    assert (await desk.check()).is_clean


async def test_risk_decides_first(desk: Desk) -> None:
    refused = await desk.buy(10, "150")  # too far from the price
    assert refused.state is S.RISK_REFUSED
    assert refused.reason
    shrunk = await desk.buy(1000)
    assert shrunk.state is S.ACCEPTED
    assert shrunk.intent.legs[0].quantity < 1000
    found = await desk.broker.find(shrunk.id)
    assert found is not None
    assert found.legs == shrunk.intent.legs
    assert await desk.at_broker() == 1


@pytest.mark.parametrize("place", ["before the question", "after a refusal", "after a yes", "for the owner"])
async def test_another_process_was_faster(desk: Desk, monkeypatch: pytest.MonkeyPatch, place: str) -> None:
    """While this one still thinks, the other one has sent the same order."""
    wish, decide, began = intent(1000), desk.risk.decide, False

    async def other_first(*given: Any) -> Any:
        nonlocal began
        if began:
            return await decide(*given)
        began = True
        mine = await decide(*given)
        assert (await desk.orders.place(wish)).state is S.ACCEPTED
        desk.ask_owner = place == "for the owner"
        # after the order of the other one there is no money left, so risk says no
        return await decide(*given) if place == "after a refusal" else mine

    async def stops(_: UUID) -> str:
        nonlocal began
        if began:
            return ""
        began = True
        assert (await desk.orders.place(wish)).state is S.ACCEPTED
        return "stopped"

    if place == "before the question":
        monkeypatch.setattr(desk.safety, "stops", stops)
    else:
        monkeypatch.setattr(desk.risk, "decide", other_first)
    order = await desk.orders.place(wish)
    found = await desk.broker.find(order.id)
    assert found is not None
    assert (order.state, order.intent.legs) == (S.ACCEPTED, found.legs)
    assert await desk.at_broker() == 1


async def test_a_live_order_reaches_nobody(desk: Desk) -> None:
    order = await desk.orders.place(intent(1, mode=Mode.LIVE))
    assert order.state is S.RISK_REFUSED
    assert await desk.at_broker() == 0


async def test_the_same_intent_is_one_order(desk: Desk) -> None:
    wish = intent(10)
    first = await desk.orders.place(wish)
    again = await desk.orders.place(wish)
    assert first == again
    desk.restart()
    assert await desk.orders.place(wish) == first
    assert await desk.at_broker() == 1


async def test_a_second_order_cannot_spend_the_same_room(desk: Desk) -> None:
    """At most 1% may be lost, and an order without a stop can lose everything: 10 shares of 100."""
    total = 0
    for item, limit in ((ACME, "100"), (OTHER, "50")):
        order = await desk.orders.place(intent(5, limit, item))
        total += order.state is S.ACCEPTED
    assert total == 2
    same = await desk.buy(1)
    assert same.state is S.RISK_REFUSED
    assert "same order" in same.reason


# ---- only the router, and only with an approval ----


def test_only_the_router_sends_and_only_the_emergency_reduces() -> None:
    root = Path(quantdesk.__file__).parent
    allowed = {
        "submit": {"orders/router.py"},
        "reduce_position": {"emergency/service.py", "emergency/watchdog.py"},
    }
    for file in root.rglob("*.py"):
        name = file.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Attribute) and node.attr in allowed:
                assert name in allowed[node.attr], f"{name} uses {node.attr}"


async def test_the_router_checks_the_approval_itself(desk: Desk) -> None:
    router = desk.orders._router
    wish = intent(5)
    now = desk.clock.now()
    order = await desk.store.add(SavedOrder(wish, S.CREATED, now, now))
    order = await desk.store.change(order.id, lambda o, _: replace(o, state=S.APPROVED))
    _, approved = await desk.risk.decide(wish, desk_reader(desk))
    assert approved is not None
    bigger = replace(wish, legs=(replace(wish.legs[0], quantity=D(6)),))
    for wrong in (replace(approved, intent=bigger), replace(approved, seal=b"made up")):
        with pytest.raises(RiskRefusedError):
            await router.send(order, wrong)
    _, for_other = await desk.risk.decide(intent(1, "50", OTHER), desk_reader(desk))
    assert for_other is not None
    with pytest.raises(RiskRefusedError):  # a real approval, but of another order
        await router.send(order, for_other)
    with pytest.raises(RiskRefusedError):  # a changed order with the old seal
        await router.send(replace(order, intent=bigger), replace(approved, intent=bigger))
    desk.clock.advance(timedelta(seconds=5))
    with pytest.raises(RiskRefusedError, match="too old"):
        await router.send(order, approved)
    assert await desk.at_broker() == 0


def desk_reader(desk: Desk) -> AccountSnapshot:
    return AccountSnapshot(desk.store, desk.books, desk.market, desk.safety, None)


async def test_two_senders_send_once(desk: Desk) -> None:
    wish, now = intent(5), desk.clock.now()
    await desk.store.add(SavedOrder(wish, S.CREATED, now, now))
    order = await desk.store.change(
        SavedOrder(wish, S.CREATED, now, now).id, lambda o, _: replace(o, state=S.APPROVED)
    )
    _, approved = await desk.risk.decide(wish, desk_reader(desk))
    assert approved is not None
    await desk.orders._router.send(order, approved)
    with pytest.raises(DuplicateOrderError):
        await desk.orders._router.send(order, approved)
    assert await desk.at_broker() == 1


async def test_without_a_connection_nothing_is_sent(desk: Desk) -> None:
    desk.connect_error = BrokerLoginError("The login has ended.")
    order = await desk.buy(1)
    assert (order.state, order.reason, order.sent_at) == (S.RISK_REFUSED, "The login has ended.", None)


# ---- unclear answers ----


async def test_a_lost_answer_is_looked_up_and_never_sent_again(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    desk.broker.faults.lose_reply = True
    order = await desk.buy(5)
    assert order.state is S.UNKNOWN
    assert "order.unknown" in caplog.text
    assert (await desk.orders.place(order.intent)).state is S.UNKNOWN
    other = await desk.orders.place(intent(5, "50", OTHER))
    assert (other.state, "not known" in other.reason) == (S.RISK_REFUSED, True)
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.ACCEPTED
    assert await desk.at_broker() == 1


async def test_an_order_that_never_arrived_needs_two_answers(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(*_: object) -> None:
        raise BrokerDownError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(SimulatedBroker, "submit", nothing)
        order = await desk.buy(5)
    desk.broker.faults.down = True
    for _ in range(3):  # no answer is not a "no"
        desk.clock.advance(MINUTE)
        await desk.orders.tick(ACCOUNT)
    unclear = await desk.orders.get(order.id)
    assert (unclear.state, unclear.missing_since) == (S.UNKNOWN, None)
    desk.broker.faults.down = False
    await desk.orders.tick(ACCOUNT)
    desk.clock.advance(timedelta(seconds=9))
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.UNKNOWN
    desk.clock.advance(SECOND)
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.NOT_RECEIVED
    assert await desk.at_broker() == 0
    assert (await desk.orders.place(order.intent)).state is S.NOT_RECEIVED  # a new one needs a new decision


async def test_an_order_that_turns_up_later_is_cancelled_and_reported(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    order = await desk.buy(5)
    await desk.store.change(order.id, lambda o, _: replace(o, state=S.NOT_RECEIVED))
    await desk.hear()
    found = await desk.broker.find(order.id)
    assert found is not None
    assert found.state is S.CANCELLED
    assert "order.contradiction" in caplog.text
    check = await desk.orders.last_check(ACCOUNT)
    assert check is not None
    assert [item.problem for item in check.findings] == [Problem.ENDED_ORDER]


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (BrokerError("too fast", code=ErrorCode.BROKER_RATE_LIMIT), S.REJECTED),
        (BrokerLoginError("log in"), S.REJECTED),
        (RuntimeError("something else"), S.UNKNOWN),
    ],
)
async def test_clear_and_unclear_answers(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, error: Exception, state: S
) -> None:
    async def fail(*_: object) -> None:
        raise error

    monkeypatch.setattr(SimulatedBroker, "submit", fail)
    assert (await desk.buy(1)).state is state


async def test_a_refusal_of_the_broker(desk: Desk) -> None:
    desk.broker.faults.refuse = "not allowed"
    order = await desk.buy(1)
    assert (order.state, "not allowed" in order.reason) == (S.REJECTED, True)


# ---- a stop in the middle ----


@pytest.mark.parametrize("arrived", [True, False])
async def test_a_stop_between_saving_and_sending(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, arrived: bool
) -> None:
    """The process ends while it sends. Afterwards there is one order or none, never two."""
    real = SimulatedBroker.submit

    async def stop(self: SimulatedBroker, *given: object) -> None:
        if arrived:
            await real(self, *given)  # type: ignore[arg-type]
        raise SystemExit

    wish = intent(5)
    with monkeypatch.context() as patch:
        patch.setattr(SimulatedBroker, "submit", stop)
        with pytest.raises(SystemExit):
            await desk.orders.place(wish)
    desk.restart()
    assert (await desk.orders.place(wish)).state is S.SUBMITTING
    for _ in range(3):
        desk.clock.advance(timedelta(seconds=21))
        await desk.orders.tick(ACCOUNT)
    found = await desk.orders.place(wish)
    assert found.state is (S.ACCEPTED if arrived else S.NOT_RECEIVED)
    assert await desk.at_broker() == int(arrived)


@pytest.mark.parametrize("state", [S.CREATED, S.APPROVED])
async def test_an_order_that_was_not_sent_goes_on_or_gets_too_old(desk: Desk, state: S) -> None:
    now, wish, old = desk.clock.now(), intent(5), intent(5, "50", OTHER)
    for item in (wish, old):
        order = await desk.store.add(SavedOrder(item, S.CREATED, now, now))
        await desk.store.change(order.id, lambda o, _: replace(o, state=state))
    desk.restart()
    assert (await desk.orders.place(wish)).state is S.ACCEPTED
    desk.clock.advance(MINUTE + SECOND)
    await desk.orders.tick(ACCOUNT)
    ended = await desk.orders.place(old)
    assert ended.state is (S.RISK_REFUSED if state is S.CREATED else S.DECLINED)
    assert await desk.at_broker() == 1


async def test_an_approved_order_can_be_refused_after_a_restart(desk: Desk) -> None:
    now, wish = desk.clock.now(), intent(5)
    order = await desk.store.add(SavedOrder(wish, S.CREATED, now, now))
    await desk.store.change(order.id, lambda o, _: replace(o, state=S.APPROVED))
    desk.safety.reasons = ("Paused.",)
    assert (await desk.orders.place(wish)).state is S.RISK_REFUSED


async def test_a_trade_that_was_not_recorded_before_the_stop(desk: Desk) -> None:
    await desk.buy(10)
    await desk.price(ACME, "100")
    desk.books.fail = PortfolioError("the database is away")
    for update in await desk.messages():
        if update.fill:
            with pytest.raises(PortfolioError):
                await desk.orders.handle(ACCOUNT, update)
        else:
            await desk.orders.handle(ACCOUNT, update)
    assert desk.held() == {}
    blocked = await desk_reader(desk).read(intent(1), desk.clock.now())
    assert "A trade is not in the ledger yet." in blocked.blocked
    desk.books.fail = None
    desk.restart()
    await desk.orders.tick(ACCOUNT)
    await desk.orders.tick(ACCOUNT)
    assert desk.held() == {ACME.id: D(10)}


# ---- messages ----


async def test_every_message_twice_and_backwards(desk: Desk) -> None:
    await desk.buy(10)
    for _ in range(4):
        await desk.price(ACME, "100", 3)
    found = await desk.messages()
    for update in [*reversed(found), *found]:
        await desk.orders.handle(ACCOUNT, update)
    (order,) = await desk.orders.newest(ACCOUNT)
    assert (order.state, order.done, desk.held()) == (S.FILLED, (D(10),), {ACME.id: D(10)})
    version = order.version
    for update in found:
        await desk.orders.handle(ACCOUNT, update)
    assert (await desk.orders.get(order.id)).version == version
    assert (await desk.check()).is_clean


async def test_a_trade_before_the_acceptance(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    real = SimulatedBroker.submit

    async def fast(self: SimulatedBroker, *given: object) -> object:
        done = await real(self, *given)  # type: ignore[arg-type]
        await desk.price(ACME, "100")
        await desk.hear()
        return done

    monkeypatch.setattr(SimulatedBroker, "submit", fast)
    order = await desk.buy(10)
    assert (order.state, order.broker_order_id != "") == (S.FILLED, True)
    assert desk.held() == {ACME.id: D(10)}


async def test_the_same_trade_with_other_numbers(desk: Desk) -> None:
    order = await desk.buy(10)
    await desk.price(ACME, "100", 4)
    await desk.hear()
    _, updates = await desk.broker.waiting(ACCOUNT, 0)
    trade = next(update for update in updates if update.fill)
    assert trade.fill is not None
    wrong = replace(trade, event_id="new", fill=replace(trade.fill, price=D(1)))
    await desk.orders.handle(ACCOUNT, wrong)
    assert desk.held() == {ACME.id: D(4)}
    check = await desk.orders.last_check(ACCOUNT)
    assert check is not None
    assert [item.problem for item in check.findings] == [Problem.TRADE]
    assert (await desk.orders.get(order.id)).done == (D(4),)


async def test_fees_that_come_later(desk: Desk) -> None:
    await desk.buy(10)
    await desk.price(ACME, "100")
    found = await desk.messages()
    trade = next(update for update in found if update.fill)
    assert trade.fill is not None
    without = replace(trade, event_id="first", fill=replace(trade.fill, fees=None))
    for update in (without, trade, without, trade):
        await desk.orders.handle(ACCOUNT, update)
    assert await desk.store.not_in_ledger(ACCOUNT) == []
    other = replace(trade, event_id="third", fill=replace(trade.fill, fees=D(9)))
    await desk.orders.handle(ACCOUNT, other)
    check = await desk.orders.last_check(ACCOUNT)
    assert check is not None
    assert not check.is_clean


async def test_a_message_about_something_else_is_left_to_the_comparison(desk: Desk) -> None:
    order = await desk.buy(1)
    update = (await desk.messages())[0]
    strange = replace(update, order=replace(update.order, client_order_id="by hand"))
    await desk.orders.handle(ACCOUNT, strange)
    await desk.orders.handle(OTHER.id, update)
    assert len([e for e in await desk.orders.story(order.id) if e.from_broker]) == 0


# ---- cancelling ----


async def test_cancel(desk: Desk) -> None:
    order = await desk.buy(10)
    assert (await desk.orders.cancel(order.id)).state is S.CANCELLED
    assert (await desk.orders.cancel(order.id)).state is S.CANCELLED
    with pytest.raises(OrderStateError):
        await desk.orders.ask_cancel(order.id)
    with pytest.raises(OrderStateError):
        await desk.orders.cancel("qd-none")


async def test_a_wish_to_cancel_is_done_at_the_next_turn(desk: Desk) -> None:
    order = await desk.buy(10)
    assert (await desk.orders.ask_cancel(order.id)).state is S.ACCEPTED
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.CANCELLED


async def test_the_rest_is_cancelled_during_a_partial_fill(desk: Desk) -> None:
    order = await desk.buy(10)
    await desk.price(ACME, "100", 4)
    order = await desk.orders.cancel(order.id)
    assert (order.state, order.done, desk.held()) == (S.CANCELLED, (D(4),), {ACME.id: D(4)})
    await desk.hear()
    assert desk.held() == {ACME.id: D(4)}
    assert (await desk.check()).is_clean


async def test_a_cancel_is_tried_again(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    order = await desk.buy(10)
    real, tries = SimulatedBroker.cancel, []

    async def lazy(self: SimulatedBroker, name: str) -> None:
        tries.append(name)
        if len(tries) == 1:
            raise BrokerDownError("no answer")
        if len(tries) > 2:  # the second one gets lost
            await real(self, name)

    monkeypatch.setattr(SimulatedBroker, "cancel", lazy)
    assert (await desk.orders.cancel(order.id)).state is S.CANCEL_REQUESTED
    assert len(tries) == 2
    await desk.orders.tick(ACCOUNT)
    assert len(tries) == 2
    desk.clock.advance(timedelta(seconds=11))
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.CANCELLED


async def test_cancel_an_order_whose_state_is_unknown(desk: Desk) -> None:
    desk.broker.faults.lose_reply = True
    order = await desk.buy(10)
    await desk.orders.cancel(order.id)
    assert (await desk.orders.get(order.id)).state is S.CANCELLED


async def test_an_order_cancelled_before_it_is_sent(desk: Desk) -> None:
    now, wish = desk.clock.now(), intent(5)
    order = await desk.store.add(SavedOrder(wish, S.CREATED, now, now))
    await desk.orders.ask_cancel(order.id)
    assert (await desk.orders.place(wish)).state is S.CREATED
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.place(wish)).state is S.RISK_REFUSED
    assert await desk.at_broker() == 0


async def test_only_entries_are_cancelled_and_exits_stay(desk: Desk) -> None:
    await desk.buy(10)
    await desk.price(ACME, "100")
    await desk.hear()
    leave = await desk.orders.place(intent(-10, "101", purpose=Purpose.EXIT))
    entry = await desk.orders.place(intent(5, "49.50", OTHER))
    assert (leave.state, entry.state) == (S.ACCEPTED, S.ACCEPTED)
    await desk.orders.cancel_entries(ACCOUNT)
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(leave.id)).state is S.ACCEPTED
    assert (await desk.orders.get(entry.id)).state is S.CANCELLED


# ---- the owner ----


async def test_the_owner_agrees_and_risk_looks_again() -> None:
    desk = await Desk(ask_owner=True).ready()
    order = await desk.buy(5)
    assert (order.state, await desk.at_broker()) == (S.WAITING_FOR_OWNER, 0)
    assert (await desk.orders.approve(order.id, by=ACCOUNT)).state is S.WAITING_FOR_OWNER
    await desk.orders.tick(ACCOUNT)
    sent = await desk.orders.get(order.id)
    assert (sent.state, sent.approved_by) == (S.ACCEPTED, ACCOUNT)
    with pytest.raises(OrderStateError):
        await desk.orders.approve(order.id, by=ACCOUNT)
    with pytest.raises(OrderStateError):
        await desk.orders.decline(order.id)
    second = await desk.orders.place(intent(5, "50", OTHER))
    desk.market.prices[OTHER.id] = "60"
    await desk.orders.approve(second.id, by=ACCOUNT)
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(second.id)).state is S.RISK_REFUSED
    assert await desk.at_broker() == 1


async def test_the_owner_declines_or_waits_too_long() -> None:
    desk = await Desk(ask_owner=True).ready()
    order = await desk.buy(5)
    assert (await desk.orders.decline(order.id)).state is S.DECLINED
    desk.clock.advance(timedelta(seconds=6))  # until then the approval of risk still counts
    order = await desk.buy(5)
    desk.clock.advance(5 * MINUTE + SECOND)
    with pytest.raises(OrderStateError, match="too long"):
        await desk.orders.approve(order.id, by=ACCOUNT)
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.EXPIRED
    assert await desk.at_broker() == 0


# ---- blocked entries ----


async def test_no_entry_before_the_first_comparison_or_long_after_the_last() -> None:
    desk = Desk()
    assert "not compared" in (await desk.buy(1)).reason
    assert await desk.orders.is_check_due(ACCOUNT)
    await desk.ready()
    assert (await desk.buy(1)).state is S.ACCEPTED
    assert not await desk.orders.is_check_due(ACCOUNT)
    desk.clock.advance(5 * MINUTE)
    assert await desk.orders.is_check_due(ACCOUNT)
    desk.clock.advance(11 * MINUTE)
    assert "too old" in (await desk.orders.place(intent(1, "50", OTHER))).reason


async def test_a_trade_by_hand_stops_entries_but_not_exits(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    await desk.buy(10)
    await desk.price(ACME, "100")
    await desk.hear()
    by_hand = intent(3, "51", OTHER)
    await desk.broker._place(by_hand.legs, by_hand.limit_price, "by hand")
    await desk.price(OTHER, "50")
    check = await desk.check()
    assert {item.problem for item in check.findings} == {Problem.POSITION, Problem.CASH}
    assert "OTHR" in caplog.text
    assert len(desk.waited) == 1
    refused = await desk.orders.place(intent(1, "50", OTHER))
    assert "do not agree" in refused.reason
    leave = await desk.orders.place(intent(-10, "100", purpose=Purpose.EXIT))
    assert leave.state is S.ACCEPTED
    desk.clock.advance(MINUTE)
    assert await desk.orders.is_check_due(ACCOUNT)
    caplog.clear()
    await desk.check()
    assert "OTHR" not in caplog.text  # the same alarm is not raised again


async def test_a_lost_connection_stops_entries_until_the_next_clean_comparison(desk: Desk) -> None:
    order = await desk.buy(10)
    await desk.orders.lost(ACCOUNT, "The connection was lost.")
    assert "do not agree" in (await desk.orders.place(intent(1, "50", OTHER))).reason
    await desk.price(ACME, "100")  # nobody hears the message
    assert (await desk.check()).is_clean
    assert (await desk.orders.get(order.id)).state is S.FILLED
    assert desk.held() == {ACME.id: D(10)}
    await desk.hear()  # and later it arrives after all
    assert desk.held() == {ACME.id: D(10)}
    assert (await desk.orders.place(intent(1, "50", OTHER))).state is S.ACCEPTED


async def test_an_ended_order_that_is_open_at_the_broker_is_cancelled(desk: Desk) -> None:
    order = await desk.buy(10)
    await desk.store.change(order.id, lambda o, _: replace(o, state=S.CANCELLED))
    assert [item.problem for item in (await desk.check()).findings] == [Problem.ENDED_ORDER]
    assert await desk.broker.open_orders(ACCOUNT) == []
    assert (await desk.check()).is_clean


async def test_a_ghost_that_cannot_be_cancelled_stays_an_alarm(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    order = await desk.buy(10)
    await desk.store.change(order.id, lambda o, _: replace(o, state=S.CANCELLED))

    async def fail(*_: object) -> None:
        raise BrokerDownError("no answer")

    monkeypatch.setattr(SimulatedBroker, "cancel", fail)
    assert not (await desk.check()).is_clean
    assert "order.ghost_not_cancelled" in caplog.text


async def test_numbers_that_never_settle_are_an_alarm(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    async def always_new(account: object) -> object:
        asked.append(1)
        return [BrokerPosition(ACME.id, "ACME", D(len(asked)))]

    monkeypatch.setattr(desk.broker, "positions", always_new)
    assert not (await desk.check()).is_clean
    assert (len(asked), len(desk.waited)) == (3, 2)


async def test_a_difference_that_goes_away_is_no_alarm(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    real, asked = desk.broker.positions, []

    async def first_wrong(account: object) -> object:
        asked.append(1)
        return [BrokerPosition(ACME.id, "ACME", D(1))] if len(asked) == 1 else await real(ACCOUNT)

    monkeypatch.setattr(desk.broker, "positions", first_wrong)
    assert (await desk.check()).is_clean


async def test_the_ledger_refuses_a_trade(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    await desk.buy(10)
    desk.books.fail = LedgerMismatchError("other numbers")
    await desk.price(ACME, "100")
    await desk.hear()
    assert "order.trade_not_recorded" in caplog.text
    check = await desk.check()
    assert Problem.TRADE in {item.problem for item in check.findings}


async def test_trouble_with_one_order_does_not_stop_the_others(desk: Desk) -> None:
    order = await desk.buy(10)
    await desk.orders.ask_cancel(order.id)
    desk.broker.faults.down = True
    await desk.orders.tick(ACCOUNT)
    assert (await desk.orders.get(order.id)).state is S.CANCEL_REQUESTED


# ---- what risk sees ----


async def test_the_snapshot() -> None:
    desk = await Desk(cash=100_000).ready()
    yesterday = desk.clock.now() - timedelta(days=1)
    desk.books.saved = [
        SavedValue(ACCOUNT, yesterday - timedelta(days=5), D(60_000), D(60_000), D(50_000)),
        SavedValue(ACCOUNT, yesterday, D(48_000), D(48_000), D(50_000)),
        SavedValue(ACCOUNT, desk.clock.now(), D(99_000), D(99_000), D(100_000)),
    ]
    await desk.buy(4)
    await desk.price(ACME, "100", 3)
    await desk.hear()
    seen = await desk_reader(desk).read(intent(1, "50", OTHER), desk.clock.now())
    assert seen.positions == {ACME.id: D(3)}
    assert [leg.quantity for order in seen.working for leg in order.legs] == [D(1)]
    assert set(seen.facts) == {ACME.id, OTHER.id}
    assert (seen.orders_last_minute, seen.entries_today) == (1, 1)
    # today's deposits are 100,000, so yesterday's 48,000 of 50,000 counts as 98,000
    assert (seen.day_start_equity, seen.peak_equity) == (D(98_000), D(110_000))
    desk.clock.advance(timedelta(days=1))
    seen = await desk_reader(desk).read(intent(1, "50", OTHER), desk.clock.now())
    assert (seen.orders_last_minute, seen.entries_today) == (0, 0)
    assert seen.day_start_equity == 99_000


async def test_the_first_day_of_an_account() -> None:
    desk = await Desk(cash=100_000).ready()
    desk.books.saved = []
    seen = await desk_reader(desk).read(intent(1), desk.clock.now())
    assert (seen.day_start_equity, seen.peak_equity) == (D(100_000), D(100_000))
    await desk.buy(4)
    await desk.price(ACME, "90")
    await desk.hear()
    seen = await desk_reader(desk).read(intent(1), desk.clock.now())
    assert seen.day_start_equity is None  # held already, and no value was saved
    desk.books.saved = [SavedValue(ACCOUNT, desk.clock.now(), D(99_000), D(99_000), D(100_000))]
    seen = await desk_reader(desk).read(intent(1), desk.clock.now())
    assert seen.day_start_equity == 100_000
    desk.books.marks.clear()
    seen = await desk_reader(desk).read(intent(1), desk.clock.now())
    assert (seen.equity, seen.day_start_equity, seen.peak_equity) == (None, None, None)


async def test_fees_that_come_later_make_an_ended_order_unsettled_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unknown(*_: object) -> None:
        return None

    monkeypatch.setattr(ShownPrice, "fees", unknown)
    order = await desk.buy()
    await desk.price(ACME, "100")
    await desk.hear()
    assert not await desk.orders.unsettled(ACCOUNT)
    (fill,) = await desk.store.fills(order.id)
    news = await desk.broker.find(order.id)
    assert news is not None
    corrected = Message("later", desk.clock.now(), news, replace(fill, fees=D(2)))
    await desk.store.change(order.id, lambda before, _: before, corrected)
    assert await desk.orders.unsettled(ACCOUNT) == {order.id}
    await desk.store.in_ledger(ACCOUNT, fill)
    assert not await desk.orders.unsettled(ACCOUNT)
