"""Failure drills: the trading process, the broker and the watchdog together (see docs/TEST_PLAN.md)."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from emergency_samples import CALL, LOW, SECOND, Post
from engine_samples import Floor, compare, rules
from hypothesis import given, settings
from hypothesis import strategies as st
from ledger_samples import details
from order_samples import ACCOUNT, ACME, OTHER, intent

from quantdesk.core.domain import Fill, OrderState, Purpose, Side
from quantdesk.core.ids import is_emergency
from quantdesk.emergency.models import Level
from quantdesk.portfolio import ledger
from quantdesk.portfolio.models import Holder, Lot
from quantdesk.strategies.models import Emergency

BUY = rules(entry=compare({"price": "close"}, ">", 1), exit=compare({"price": "close"}, "<", 1))


class Building(Floor):
    """The trading process and the watchdog, at the same broker."""

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.post = Post(directory, self.clock, self.broker)

    async def press(self, level: Level) -> None:
        self.post.database.press(level)
        self.level.now = Emergency(level)
        self.safety.reasons = ("emergency",)
        self.safety.stopped = "The watchdog closes this account now." if level >= Level.FLATTEN else ""

    async def look_on(self, count: int, price: str, size: int = 10_000) -> None:
        self.post.size = size
        self.post.prices[ACME.id] = price
        for _ in range(count):
            await self.post.seconds(1)
            await self.hear()
            await self.engine.cycle(ACCOUNT)


@pytest.fixture
async def building(tmp_path: Path) -> Building:
    floor = Building(tmp_path)
    await floor.price(ACME, "100")
    await floor.price(OTHER, "50")
    await floor.ready()
    return floor


async def test_f15_the_kill_switch_during_a_partial_fill(building: Building) -> None:
    building.deploy(BUY)
    await building.minute("100", size=7)
    await building.seconds(1, "100", size=7)
    (entry,) = await building.all()
    assert entry.state is OrderState.PARTLY_FILLED
    assert building.held() == {ACME.id: 7}
    await building.press(Level.FLATTEN)
    await building.look_on(40, "100", size=3)
    (entry,) = await building.all()
    assert entry.state is OrderState.CANCELLED
    assert 7 <= entry.done[0] < entry.intent.legs[0].quantity
    assert await building.post.held() == {}
    assert building.held() == {}
    check = await building.check()
    assert check.is_clean, check.findings
    await building.minute("100")
    assert len(await building.all()) == 1  # nothing begins again


async def test_f08_without_the_database_the_watchdog_cancels(building: Building) -> None:
    order = await building.buy(5, "99")
    assert order.state is OrderState.ACCEPTED
    await building.post.seconds(2)
    building.post.database.down, building.post.trader_lives = True, False
    await building.post.seconds(32)
    assert await building.post.orders() == []
    assert building.post.local().standing.level is Level.CANCEL


async def test_nothing_is_sold_twice_when_the_emergency_begins_during_an_exit(building: Building) -> None:
    """The exit of the strategy is on its way when a person presses the button."""
    await building.buy(10)
    await building.price(ACME, "100")
    await building.hear()
    assert building.held() == {ACME.id: 10}
    leaving = await building.orders.place(intent(-10, "101", purpose=Purpose.EXIT))
    assert leaving.state is OrderState.ACCEPTED
    await building.press(Level.FLATTEN)
    late = await building.orders.place(intent(-10, "99", purpose=Purpose.EXIT))
    assert (late.state, "The watchdog closes" in late.reason) == (OrderState.RISK_REFUSED, True)
    await building.look_on(30, "100")
    assert await building.post.held() == {}
    assert building.held() == {}


async def test_the_trader_was_away_during_the_emergency(building: Building) -> None:
    """Its connection was broken. Later it reads the trades of the watchdog, each of them once."""
    await building.buy(10)
    await building.price(ACME, "100")
    await building.hear()
    await building.press(Level.FLATTEN)
    building.post.prices[ACME.id] = "100"
    await building.post.seconds(20)
    assert await building.post.held() == {}
    assert building.held() == {ACME.id: 10}
    building.restart()
    building.seen = 10**9
    for _ in range(2):
        assert (await building.check()).is_clean
    assert building.held() == {}
    closing = [line for line in building.books.lines if is_emergency(line.change.details.order_id or "")]
    assert [line.change.details.purpose for line in closing] == [Purpose.EMERGENCY]


async def test_an_open_emergency_order_is_named_in_the_comparison(building: Building) -> None:
    await building.buy(10)
    await building.price(ACME, "100")
    await building.hear()
    await building.press(Level.FLATTEN)
    building.post.prices.clear()
    await building.post.seconds(12)
    texts = [finding.text for finding in (await building.check()).findings]
    assert "An emergency order is still working." in texts


# ---- whatever happens, nothing is opened ----

moment = st.tuples(
    st.sampled_from(["100", "97", "103", "60"]),
    st.sampled_from([1, 3, 1000]),
    st.sampled_from(["", "", "", "restart", "lose", "down", "up", "refuse", "by hand", "database"]),
    st.integers(1, 12),
)


@settings(max_examples=120, deadline=None)
@given(
    held=st.tuples(*[st.integers(-9, 9)] * 4),
    moments=st.lists(moment, min_size=1, max_size=12),
    entries=st.lists(st.integers(1, 9), max_size=2),
)
def test_flatten_never_opens_or_enlarges_a_position(
    held: tuple[int, ...], moments: Sequence[tuple[str, int, str, int]], entries: Sequence[int]
) -> None:
    asyncio.run(_flatten(held, moments, entries))


async def _flatten(
    held: tuple[int, ...], moments: Sequence[tuple[str, int, str, int]], entries: Sequence[int]
) -> None:
    with TemporaryDirectory() as directory:
        post = Post(Path(directory))
        await post.hold(**dict(zip(("acme", "other", "low", "call"), held, strict=True)))
        for item, price in ((ACME, "100"), (OTHER, "50"), (LOW, "2.00"), (CALL, "1.00")):
            await post.price(item, price)
        for quantity in entries:
            await post.place(ACME, quantity, "90")
        post.database.press(Level.FLATTEN)
        await post.seconds(1)  # the entries are gone now
        before = await post.held()
        for price, size, event, seconds in moments:
            post.size = size
            post.prices[ACME.id] = price
            match event:
                case "restart":
                    post.wake()
                case "lose":
                    post.broker.faults.lose_reply = True
                case "down" | "up":
                    post.broker.faults.down = event == "down"
                case "refuse":
                    post.broker.faults.refuse = "halted"
                case "database":
                    post.database.down = not post.database.down
                case "by hand" if not post.broker.faults.down:
                    # Without a connection nobody can see this. The runbook says: cancel our orders first.
                    before = await _closed_by_hand(post, before)
                case _:
                    pass
            for _ in range(seconds):
                await post.seconds(1)
                before = await _smaller(post, before)
        post.broker.faults.down, post.size, post.prices[ACME.id] = False, 1000, "100"
        for _ in range(60):
            await post.seconds(1)
            before = await _smaller(post, before)
        assert before == {}


async def _smaller(post: Post, before: dict[str, D]) -> dict[str, D]:
    down, post.broker.faults.down = post.broker.faults.down, False
    now = await post.held()
    post.broker.faults.down = down
    for symbol, quantity in now.items():
        old = before.get(symbol, D(0))
        assert quantity * old > 0, f"{symbol} went from {old} to {quantity}"
        assert abs(quantity) <= abs(old)
    return now


async def _closed_by_hand(post: Post, before: dict[str, D]) -> dict[str, D]:
    """The person sells half in the broker's own app. The watchdog sees it within a second."""
    async with post.broker._storage.change() as books:
        quantity, price = books.held.get(ACME.id, (D(0), D(0)))
        half = D(int(quantity / 2))
        if half:
            books.held[ACME.id] = (half, price)
    if half:
        post.clock.advance(SECOND)
        await post.watchdog.look()
        return before | {ACME.symbol: half}
    return before


# ---- one emergency fill for several strategies ----


@given(
    parts=st.lists(st.integers(1, 40), min_size=1, max_size=5),
    sold=st.integers(1, 250),
    short=st.booleans(),
    fees=st.sampled_from([None, D("0"), D("1.37")]),
)
def test_a_shared_fill_adds_up(parts: list[int], sold: int, short: bool, fees: D | None) -> None:
    sign = -1 if short else 1
    lots = {
        Holder(ACME.id, ACCOUNT if n == 0 else intent(1).intent_id): Lot(D(sign * q), D(sign * q * 90))
        for n, q in enumerate(parts)
    }
    side = Side.BUY if short else Side.SELL
    fill = Fill("f1", "qd-x1", ACME.id, side, D(sold), D(95), fees, details().at)
    changes = ledger.shared_fill(ACME, fill, lots, replace(details(), reference="fill/f1"))
    after = ledger.after(lots, changes)
    total = sum((lot.quantity for lot in after.values()), D(0))
    assert total == sign * (sum(parts) - sold)
    for holder in lots:
        left = after.get(holder, Lot()).quantity * sign
        assert 0 <= left <= lots[holder].quantity * sign
    references = [change.details.reference for change in changes]
    assert references[0] == "fill/f1"
    assert len(set(references)) == len(references)
    if fees is None:
        assert not changes[0].fees_known
        assert all(change.fees_known for change in changes[1:])
