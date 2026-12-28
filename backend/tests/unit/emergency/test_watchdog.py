"""The watchdog against a broker that it cannot trust, with and without a database."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from emergency_samples import CALL, HIGH, LOW, SECOND, Post
from order_samples import ACCOUNT, ACME, OTHER

from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.brokers.errors import BrokerDownError, BrokerRejectedError
from quantdesk.core.domain import OrderState as S
from quantdesk.core.domain import Side
from quantdesk.core.ids import client_order_id, emergency_order_id, is_emergency
from quantdesk.emergency.models import Contact, Level
from quantdesk.emergency.runbook import STEPS, reach, text


@pytest.fixture
def post(tmp_path: Path) -> Post:
    return Post(tmp_path)


# ---- level 2: cancel ----


async def test_cancel_keeps_what_protects(post: Post) -> None:
    await post.hold(acme=10, other=-10)
    entry = await post.place(ACME, 5, "90")
    stop = await post.place(ACME, -10, "120")
    cover = await post.place(OTHER, 10, "40")
    too_much = await post.place(OTHER, 1, "41")  # together they would cross zero
    post.database.press(Level.PAUSE)
    await post.seconds(3)
    assert len(await post.orders()) == 4
    post.database.press(Level.CANCEL)
    await post.seconds(1)
    assert {order.client_order_id for order in await post.orders()} == {stop, cover}
    states = {order.client_order_id: order.state for order in await post.every_order()}
    assert (states[entry], states[too_much]) == (S.CANCELLED, S.CANCELLED)
    await post.seconds(2)
    assert "No order that could open a position" in post.said
    late = await post.place(ACME, 5, "90")  # it was on its way
    await post.seconds(1)
    assert late not in {order.client_order_id for order in await post.orders()}


async def test_one_order_that_cannot_be_cancelled_does_not_save_the_others(
    post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await post.place(ACME, 5, "90"), await post.place(ACME, 6, "90")
    cancel = SimulatedBroker.cancel

    async def some(self: SimulatedBroker, order_id: str) -> None:
        if order_id == first:
            raise BrokerRejectedError("no")
        await cancel(self, order_id)

    monkeypatch.setattr(SimulatedBroker, "cancel", some)
    post.database.press(Level.CANCEL)
    await post.seconds(2)
    assert [order.client_order_id for order in await post.orders()] == [first]
    assert second != first
    assert "No order that could" not in post.said


# ---- level 3: flatten ----


async def test_flatten_closes_long_and_short(post: Post) -> None:
    await post.hold(acme=30, other=-20)
    await post.price(ACME, "100")
    await post.price(OTHER, "50")
    await post.place(ACME, -30, "120")
    await post.place(ACME, 5, "90")
    post.database.press(Level.FLATTEN)
    await post.seconds(1)
    assert await post.orders() == []
    await post.seconds(8)
    assert await post.held() == {"ACME": D(30), "OTHR": D(-20)}  # the last orders can still arrive
    await post.seconds(5)
    assert await post.held() == {}
    limits = {
        o.legs[0].side: o.limit_price for o in await post.every_order() if is_emergency(o.client_order_id)
    }
    assert limits == {Side.SELL: D("99.50"), Side.BUY: D("50.25")}
    await post.seconds(20)
    assert "Every position is closed." in post.said
    assert post.local().done
    assert len(await post.every_order()) == 4


async def test_each_try_accepts_a_bit_more_up_to_the_limit(post: Post) -> None:
    await post.hold(acme=30)
    await post.price(ACME, "100")
    post.prices.clear()  # nobody trades
    post.database.press(Level.FLATTEN)
    await post.seconds(90)
    limits = [order.limit_price for order in await post.every_order()]
    assert limits[:5] == [D("99.50"), D("99.00"), D("98.50"), D("98.00"), D("98.00")]
    assert len(await post.orders()) <= 1
    assert await post.held() == {"ACME": D(30)}


async def test_flatten_never_crosses_zero_when_fills_are_small(post: Post) -> None:
    await post.hold(acme=30)
    post.size = 7
    await post.price(ACME, "100")
    post.database.press(Level.FLATTEN)
    lowest = D(30)
    for _ in range(80):
        await post.seconds(1)
        lowest = min(lowest, (await post.held()).get("ACME", D(0)))
    assert lowest == 0
    assert await post.held() == {}


async def test_a_lost_answer_makes_no_second_sale(post: Post) -> None:
    await post.hold(acme=30)
    await post.price(ACME, "100")
    post.prices.clear()
    post.database.press(Level.FLATTEN)
    await post.seconds(10)
    post.broker.faults.lose_reply = True
    await post.seconds(4)
    assert len(await post.orders()) == 1
    post.wake()
    await post.seconds(4)
    assert len(await post.every_order()) == 1
    await post.price(ACME, "100")
    await post.seconds(5)
    assert await post.held() == {}


async def test_an_order_that_was_not_found_waits_before_the_next_try(
    post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may only be slow. Two orders at the same time could close more than there is."""
    await post.hold(acme=30)
    await post.price(ACME, "100")
    tried = []

    async def lost(self: object, account: object, item: object, size: D, limit: D, order_id: str) -> None:
        tried.append(post.clock.now())
        raise BrokerDownError("no answer")

    monkeypatch.setattr(SimulatedBroker, "reduce_position", lost)
    post.database.press(Level.FLATTEN)
    await post.seconds(32)
    gaps = [later - earlier for earlier, later in pairwise(tried)]
    assert gaps
    assert all(gap >= timedelta(seconds=10) for gap in gaps)


async def test_what_was_sold_short_goes_before_what_covers_it(post: Post) -> None:
    await post.hold(high=-2, low=2, acme=100, other=5)
    for item, price in ((HIGH, "2.00"), (LOW, "0.50"), (ACME, "100"), (OTHER, "50")):
        await post.price(item, price)
    del post.prices[HIGH.id]  # nobody sells it yet
    post.database.press(Level.FLATTEN)
    await post.seconds(20)
    assert await post.held() == {HIGH.symbol: D(-2), LOW.symbol: D(2), "ACME": D(100)}
    post.prices[HIGH.id] = "2.00"
    await post.seconds(25)
    assert await post.held() == {}
    first = next(o for o in await post.every_order() if o.legs[0].instrument_id == HIGH.id)
    assert first.limit_price == D("2.10")  # options may move 5% in the first try


async def test_a_cheap_option_moves_at_least_one_tick(post: Post) -> None:
    await post.hold(call=1)
    await post.price(CALL, "0.05")
    post.database.press(Level.FLATTEN)
    await post.seconds(12)
    assert (await post.every_order())[0].limit_price == D("0.04")


async def test_nothing_is_sent_while_the_market_is_closed(post: Post) -> None:
    await post.hold(acme=30)
    await post.price(ACME, "100")
    entry = await post.place(ACME, 1, "90")
    post.hours.is_open_now = False
    post.database.press(Level.FLATTEN)
    await post.seconds(600)
    assert [order.client_order_id for order in await post.every_order()] == [entry]
    assert post.said.count("The market is closed") == 1
    assert post.told.texts == []
    post.hours.is_open_now = True
    await post.seconds(10)
    assert await post.held() == {}


async def test_a_person_is_told_what_cannot_be_closed(post: Post) -> None:
    await post.hold(acme=30, other=3)
    await post.price(OTHER, "50")
    async with post.broker._storage.change() as books:
        books.prices.pop(ACME.id, None)
    post.database.press(Level.FLATTEN)
    await post.seconds(200)
    assert await post.held() == {"ACME": D(30)}
    assert "ACME cannot be closed by software" in post.said
    (told,) = post.told.texts
    assert "still open: ACME. Call the broker: +1 555 0100, https://broker.example." in told[1]
    await post.seconds(900)
    assert len(post.told.texts) == 2


async def test_a_position_that_the_program_does_not_know(post: Post, monkeypatch: pytest.MonkeyPatch) -> None:
    await post.hold(acme=30)
    positions = SimulatedBroker.positions

    async def strange(self: SimulatedBroker, account: Any) -> list[Any]:
        return [replace(item, instrument_id=None, symbol="???") for item in await positions(self, account)]

    monkeypatch.setattr(SimulatedBroker, "positions", strange)
    post.database.press(Level.FLATTEN)
    await post.seconds(15)
    assert "??? cannot be closed by software" in post.said


async def test_a_refusal_of_the_broker_is_written_down(post: Post) -> None:
    await post.hold(acme=30)
    await post.price(ACME, "100")
    post.broker.faults.refuse = "halted"
    post.database.press(Level.FLATTEN)
    await post.seconds(12)
    assert "halted" in post.said
    await post.seconds(15)
    assert await post.held() == {}


# ---- level 4: lockout ----


async def test_lockout_cancels_and_then_forgets_the_login(post: Post) -> None:
    await post.hold(acme=30)
    stop, _ = await post.place(ACME, -30, "120"), await post.place(ACME, 5, "90")
    await post.seconds(1)
    assert [item.login for item in post.memory.kept] == [{"cash": "1"}]
    post.database.press(Level.LOCKOUT)
    await post.seconds(2)
    assert (post.database.locked, post.memory.kept) == ([ACCOUNT], [])
    await post.seconds(1)
    assert "No order that could" in post.said  # also what was written last
    assert [order.client_order_id for order in await post.orders()] == [stop]
    reached = len(post.reached)
    await post.seconds(100)
    assert len(post.reached) == reached


async def test_lockout_without_the_database(post: Post) -> None:
    await post.seconds(1)
    post.database.down = True
    post.raise_here(Level.LOCKOUT)
    await post.seconds(4)
    assert post.memory.kept == []
    post.wake()
    await post.seconds(4)
    post.database.down = False
    await post.seconds(4)
    assert (post.database.level, post.database.locked) == (Level.LOCKOUT, [ACCOUNT])


async def test_lockout_also_works_if_the_broker_does_not_answer(post: Post) -> None:
    await post.seconds(1)
    post.broker.faults.down = True
    post.database.press(Level.LOCKOUT)
    await post.seconds(75)
    assert post.database.locked == [ACCOUNT]


async def test_a_new_login_after_a_lockout_is_not_thrown_away(post: Post) -> None:
    post.database.press(Level.LOCKOUT)
    await post.seconds(3)
    post.clock.advance(SECOND)
    post.database.locked.clear()
    post.database.accounts = [replace(post.database.accounts[0], connected_at=post.clock.now())]
    entry = await post.place(ACME, 5, "90")
    await post.seconds(120)
    assert post.database.locked == []
    assert entry not in {order.client_order_id for order in await post.orders()}


# ---- silence ----


async def test_a_silent_trader_leads_to_level_two(post: Post) -> None:
    entry = await post.place(ACME, 5, "90")
    await post.seconds(60)
    assert post.told.texts == []
    post.trader_lives = False
    await post.seconds(30)
    assert len(await post.orders()) == 1
    await post.seconds(1)
    assert await post.orders() == []
    assert post.local().standing.level is Level.CANCEL
    await post.seconds(1)
    assert post.database.level is Level.CANCEL
    ((code, told),) = post.told.texts
    assert (code, "gave no sign for 30 seconds" in told, "+1 555 0100" in told) == (
        "PROCESS_STOPPED",
        True,
        True,
    )
    assert entry
    await post.seconds(60)
    assert len(post.told.texts) == 1


async def test_a_trader_that_never_starts_is_silent_too(post: Post) -> None:
    post.database.signs.clear()
    post.trader_lives = False
    await post.seconds(31)
    assert post.local().standing.level is Level.NORMAL
    await post.seconds(1)
    assert post.local().standing.level is Level.CANCEL


async def test_a_computer_that_slept_is_no_emergency(post: Post) -> None:
    await post.seconds(5)
    post.clock.advance(timedelta(hours=9))
    await post.watchdog.look()
    await post.seconds(60)
    assert post.local().standing.level is Level.NORMAL
    post.clock.advance(timedelta(hours=9))
    post.database.down = True
    await post.watchdog.look()
    assert post.local().standing.level is Level.NORMAL


async def test_a_restart_gives_the_others_time(post: Post) -> None:
    post.trader_lives = False
    await post.seconds(20)
    post.clock.advance(timedelta(minutes=5))
    post.wake()
    await post.seconds(29)
    assert post.local().standing.level is Level.NORMAL


# ---- without the database ----


async def test_the_kill_switch_works_without_the_application_and_the_database(post: Post) -> None:
    """Everything else is gone, also after a restart of the watchdog itself."""
    await post.hold(acme=30)
    await post.price(ACME, "100")
    entry = await post.place(ACME, 5, "90")
    await post.seconds(2)
    post.database.down, post.trader_lives = True, False
    post.wake()
    post.raise_here(Level.CANCEL, "I do not trust it")
    await post.seconds(1)
    assert await post.orders() == []
    post.raise_here(Level.FLATTEN)
    await post.seconds(15)
    assert await post.held() == {}
    post.wake()
    await post.seconds(5)
    assert {o.client_order_id for o in await post.every_order() if not is_emergency(o.client_order_id)} == {
        entry
    }
    assert post.database.events == []
    post.database.down = False
    await post.seconds(2)
    assert post.database.level is Level.FLATTEN
    assert "I do not trust it" in post.said
    assert "Every position is closed." in post.said
    assert post.local().waiting == ()
    texts = post.said
    await post.seconds(5)
    assert post.said == texts


async def test_a_database_that_stays_away_leads_to_level_two(post: Post) -> None:
    entry = await post.place(ACME, 5, "90")
    await post.seconds(2)
    post.database.down = True
    await post.seconds(29)
    assert [order.client_order_id for order in await post.orders()] == [entry]
    await post.seconds(2)
    assert await post.orders() == []
    assert "database does not answer" in post.told.texts[0][1]


async def test_the_way_back_is_followed_but_never_over_something_new(post: Post) -> None:
    post.database.press(Level.CANCEL)
    await post.seconds(2)
    post.database.press(Level.NORMAL)
    await post.seconds(1)
    assert post.local().standing.level is Level.NORMAL
    post.raise_here(Level.CANCEL)
    await post.seconds(1)
    assert (post.database.level, post.local().standing.level) == (Level.CANCEL, Level.CANCEL)
    assert post.raise_here(Level.PAUSE).standing.level is Level.CANCEL


async def test_a_level_from_the_command_line_survives_a_look_that_already_began(post: Post) -> None:
    """It arrives after the disk was sent, but before the level of the database is used."""
    await post.seconds(1)
    standings = await post.database.standings()
    post.raise_here(Level.FLATTEN)
    post.watchdog._follow(standings)
    assert post.local().standing.level is Level.FLATTEN


# ---- the connection to the broker ----


async def test_the_connection_is_tried_before_it_is_needed(post: Post) -> None:
    await post.seconds(5)
    assert len(post.reached) == 1
    post.broker.faults.down = True
    await post.seconds(60)
    assert post.told.texts == []
    await post.seconds(15)
    ((code, told),) = post.told.texts
    assert (code, "In an emergency it could do nothing" in told) == ("BROKER_DOWN", True)
    post.broker.faults.down = False
    post.database.accounts = [replace(post.database.accounts[0], login={"cash": "2"})]
    await post.seconds(70)
    assert [item.login["cash"] for item in post.reached] == ["1", "2"]


async def test_an_account_with_an_error_does_not_stop_the_others(
    post: Post, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    other = uuid4()
    post.database.accounts.insert(0, replace(post.database.accounts[0], account_id=other))
    post.database.signs[other] = post.clock.now() + timedelta(hours=1)
    reach = post.reach

    async def broken(known: Any) -> Any:
        if known.account_id == other:
            raise RuntimeError("broken")
        return await reach(known)

    monkeypatch.setattr(post, "reach", broken)
    post.wake()
    entry = await post.place(ACME, 5, "90")
    post.database.press(Level.CANCEL)
    await post.seconds(1)
    assert entry not in {order.client_order_id for order in await post.orders()}
    await post.seconds(15)
    assert "watchdog.no_broker" in caplog.text
    assert [code for code, _ in post.told.texts] == ["BROKER_DOWN"]


# ---- small things ----


def test_a_file_that_cannot_be_read_is_a_pause(post: Post) -> None:
    post.raise_here(Level.CANCEL)
    path = post.files._path(ACCOUNT)
    path.write_text("{")
    assert post.local().standing.level is Level.PAUSE
    assert "cannot be read" in post.local().standing.reason


async def test_a_broken_file_is_repaired_from_the_database(post: Post) -> None:
    await post.seconds(1)
    post.raise_here(Level.PAUSE)
    post.files._path(ACCOUNT).write_text("{")
    await post.seconds(1)
    assert post.local().standing.level is Level.NORMAL


def test_order_ids_never_look_alike() -> None:
    ids = [uuid4() for _ in range(50)]
    assert all(is_emergency(emergency_order_id(i)) and not is_emergency(client_order_id(i)) for i in ids)
    assert {len(make(i)) for i in ids for make in (emergency_order_id, client_order_id)} == {35}


def test_the_runbook_says_whom_to_call() -> None:
    assert "+1 555" in text(Contact("+1 555", ""))
    assert "No phone number" in reach(Contact())
    assert all(step in text(Contact()) for step in STEPS)
