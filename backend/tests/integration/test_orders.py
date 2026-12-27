"""Orders in the real database, with the simulated broker in its own file."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, build_container
from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.brokers.models import BrokerName, BrokerOrder
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.domain import Fill, Leg, Mode, OrderIntent, Purpose, Quote, Side, Timeframe
from quantdesk.core.domain import OrderState as S
from quantdesk.core.ids import new_trace_id
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository
from quantdesk.orders.errors import OrderStateError, RecordsDifferError
from quantdesk.orders.models import Check, Finding, Message, Part, Problem, SavedOrder
from quantdesk.orders.repository import SavedOrders
from quantdesk.portfolio.models import Details

OWNER, STRATEGY = uuid4(), uuid4()
HALF = timedelta(minutes=30)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(datetime(2026, 3, 2, 16, tzinfo=UTC))


class Trading:
    def __init__(self, container: Container, account: UUID, item: UUID) -> None:
        self.container, self.account, self.item = container, account, item
        self.orders = container.orders

    async def price(self, middle: str) -> None:
        now, cent = self.container.clock.now(), D("0.01")
        bid, ask, many = D(middle) - cent, D(middle) + cent, D(1000)
        async with self.container.database.transaction() as session:
            await LiveRepository(session).save_price(
                LivePrice(self.item, bid, ask, many, many, None, now, now, None)
            )
        broker = await self.container.brokers.of(self.account)
        assert isinstance(broker, SimulatedBroker)
        await broker.on_quote(Quote(self.item, bid, ask, many, many, now, now))

    async def hear(self) -> None:
        broker = await self.container.brokers.of(self.account)
        assert isinstance(broker, SimulatedBroker)
        for update in (await broker.waiting(self.account, 0))[1]:
            await self.orders.handle(self.account, update)

    def wish(self, quantity: int, limit: str = "100.10", purpose: str = Purpose.ENTRY) -> OrderIntent:
        side = Side.BUY if quantity > 0 else Side.SELL
        leg = Leg(self.item, side, D(abs(quantity)), purpose == Purpose.ENTRY)
        now = self.container.clock.now()
        return OrderIntent(
            uuid4(),
            self.account,
            STRATEGY,
            Mode.PAPER,
            (leg,),
            D(limit),
            purpose,
            now,
            new_trace_id(self.container.clock),
        )


async def month_of_days(container: Container, item: UUID, swing: str = "0") -> None:
    """Every second day closes higher by `swing`."""
    now = container.clock.now()
    days = [d for d in container.calendar.sessions(now - timedelta(days=50), now) if d.closes < now][-25:]
    price = D(100)
    rows = tuple(
        RawBar(d.opens, d.closes, price, price + D(swing), price, price + D(swing) * (i % 2), D(1_000_000))
        for i, d in enumerate(days)
    )
    series = Series(item, Timeframe.D1, "sample", Adjustment.RAW)
    await container.history.save(
        Incoming(series, days[0].opens, days[-1].closes, rows, ((b"x", "csv"),)),
        by=OWNER,
        accept_reason="made up",
    )


@pytest.fixture
async def trading(container: Container) -> AsyncIterator[Trading]:
    account = (await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)).id
    await container.portfolio.deposit(account, D(100_000), Details(container.clock.now(), "start", "t"))
    await container.brokers.connect(account, BrokerName.SIMULATED, {"cash": "100000"}, by=OWNER)
    item = await add_share(container)
    await container.livedata.watch(item)
    await month_of_days(container, item)
    found = Trading(container, account, item)
    await found.price("100")
    yield found


async def test_the_whole_way_through_the_database(trading: Trading, settings: Settings) -> None:
    orders, account = trading.orders, trading.account
    assert "not compared" in (await orders.place(trading.wish(5))).reason
    assert (await orders.reconcile(account)).is_clean
    wish = trading.wish(5)
    order = await orders.place(wish)
    assert order.state is S.ACCEPTED, order.reason
    assert await orders.place(wish) == order
    await trading.price("100")
    await trading.hear()
    await trading.hear()
    again = build_container(settings, trading.container.clock)  # another process
    try:
        saved = await again.orders.get(order.id)
        assert (saved.state, saved.done) == (S.FILLED, (D(5),))
        value = await again.portfolio.value(account)
        assert [(held.quantity, held.average_price) for held in value.held] == [(D(5), D("100.01"))]
        assert (await again.orders.reconcile(account)).is_clean
    finally:
        await again.close()
    story = await orders.story(order.id)
    assert {e.state for e in story if e.from_broker} == {S.ACCEPTED, S.FILLED}
    assert [e.state for e in story if not e.from_broker].count(S.FILLED) == 1
    decisions = await trading.container.risk.newest(account)
    assert decisions[0].intent.trace_id == wish.trace_id


async def test_two_processes_place_the_same_order(trading: Trading, settings: Settings) -> None:
    await trading.orders.reconcile(trading.account)
    other = build_container(settings, trading.container.clock)
    wish = trading.wish(5)
    try:
        await asyncio.gather(trading.orders.place(wish), other.orders.place(wish))
    finally:
        await other.close()
    broker = await trading.container.brokers.of(trading.account)
    assert len(await broker.open_orders(trading.account)) == 1
    assert (
        await trading.orders.get(SavedOrder(wish, S.CREATED, wish.created_at, wish.created_at).id)
    ).state is S.ACCEPTED


async def test_the_store(container: Container, trading: Trading, clock: SimulatedClock) -> None:
    """What the fast tests do not reach, because they keep everything in memory."""
    store, now = SavedOrders(container.database), clock.now()
    order = await store.add(SavedOrder(trading.wish(5), S.CREATED, now, now, planned_loss=D("1.5")))
    assert await store.add(replace(order, reason="other")) == order
    assert await store.get(order.id) == order
    assert await store.get("qd-none") is None
    with pytest.raises(OrderStateError):
        await store.change("qd-none", lambda o, _: o)
    same = await store.change(order.id, lambda o, _: o)
    assert same.version == 1

    def refuse(_: SavedOrder, __: object) -> SavedOrder:
        raise RuntimeError

    sent = await store.change(order.id, lambda o, _: replace(o, state=S.APPROVED, sent_at=now))
    await container.brokers.of(trading.account)
    broker_order = await _news(trading, sent)
    fill = Fill("f-1", order.id, trading.item, Side.BUY, D(2), D(100), None, now)
    message = Message("m-1", now, broker_order, fill)
    with pytest.raises(RuntimeError):
        await store.change(order.id, refuse, message)
    assert await store.not_in_ledger(trading.account) == []  # all or nothing
    seen: list[tuple[D, ...]] = []

    def look(o: SavedOrder, traded: tuple[D, ...]) -> SavedOrder:
        seen.append(traded)
        return o

    await store.change(order.id, look, message)
    await store.change(order.id, look, message)
    assert seen == [(D(2),)]
    ((_, waiting),) = await store.not_in_ledger(trading.account)
    better = replace(fill, fees=D("0.5"))
    await store.change(order.id, look, Message("m-2", now, broker_order, better))
    await store.in_ledger(trading.account, waiting)  # the fees changed in the meantime
    assert [found for _, found in await store.not_in_ledger(trading.account)] == [better]
    await store.in_ledger(trading.account, better)
    assert await store.not_in_ledger(trading.account) == []
    with pytest.raises(RecordsDifferError):
        await store.change(order.id, look, Message("m-3", now, broker_order, replace(fill, quantity=D(3))))
    assert await store.sent_since(trading.account, now) == 1
    assert await store.entries_since(trading.account, STRATEGY, now) == 1
    assert await store.entries_since(trading.account, uuid4(), now) == 0
    bad = Check(trading.account, now, (Finding(Problem.CASH, "different", "USD", D(1), D(2)),))
    clean = Check(trading.account, now)
    for check in (clean, bad):
        await store.save_check(check)
    assert await store.last_check(trading.account) == bad
    assert await store.last_check(trading.account, clean=True) == clean


async def test_changes_at_the_same_moment_are_all_kept(trading: Trading, clock: SimulatedClock) -> None:
    store, now = SavedOrders(trading.container.database), clock.now()
    order = await store.add(SavedOrder(trading.wish(5), S.CREATED, now, now))
    add_one = lambda o, _: replace(o, reason=o.reason + "x")  # noqa: E731
    await asyncio.gather(*(store.change(order.id, add_one) for _ in range(8)))
    saved = await store.get(order.id)
    assert saved is not None
    assert (saved.reason, saved.version) == ("x" * 8, order.version + 8)


async def test_fees_after_the_trade_is_in_the_ledger(trading: Trading, clock: SimulatedClock) -> None:
    store, now = SavedOrders(trading.container.database), clock.now()
    order = await store.add(SavedOrder(trading.wish(5), S.CREATED, now, now))
    fill = Fill("f-9", order.id, trading.item, Side.BUY, D(2), D(100), None, now)
    news = await _news(trading, order)
    await store.change(order.id, lambda o, _: o, Message("m-1", now, news, fill))
    await store.in_ledger(trading.account, fill)
    assert await store.not_in_ledger(trading.account) == []
    better = replace(fill, fees=D("0.5"))
    await store.change(order.id, lambda o, _: o, Message("m-2", now, news, better))
    assert [found for _, found in await store.not_in_ledger(trading.account)] == [better]


async def _news(trading: Trading, order: SavedOrder) -> BrokerOrder:
    return BrokerOrder(
        order.id, "b", order.intent.legs, D(1), S.ACCEPTED, (D(0),), trading.container.clock.now()
    )


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM orders",
        "UPDATE order_events SET text = ''",
        "DELETE FROM order_events",
        "UPDATE fills SET quantity = 1",
        "DELETE FROM fills",
        "UPDATE reconciliations SET findings = '[]'",
    ],
)
async def test_the_application_cannot_rewrite_the_past(container: Container, change: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with container.database.transaction() as session:
            await session.execute(text(change))


async def test_the_database_refuses_a_live_order(trading: Trading, clock: SimulatedClock) -> None:
    live = replace(trading.wish(1), mode=Mode.LIVE)
    with pytest.raises(IntegrityError, match="only_paper"):
        await SavedOrders(trading.container.database).add(
            SavedOrder(live, S.CREATED, clock.now(), clock.now())
        )


async def test_routes(trading: Trading) -> None:
    app = create_app(trading.container)
    trader = browser(app)
    person = await trading.container.access.invite("Trader", Role.OWNER)
    trader.cookies.set("__Host-session", await sign_in(trading.container, person.user_id))
    checks = f"/api/v1/orders/checks/{trading.account}"
    assert (await trader.get(checks)).json() == {"at": None, "agrees": False, "findings": []}
    await trading.orders.reconcile(trading.account)
    assert (await trader.get(checks)).json()["agrees"] is True
    order = await trading.orders.place(trading.wish(5, "99"))
    listed = (await trader.get("/api/v1/orders", params={"account_id": str(trading.account)})).json()
    assert [(item["client_order_id"], item["state"]) for item in listed] == [(order.id, "accepted")]
    path = f"/api/v1/orders/{order.id}"
    assert (await trader.post(path + "/cancel")).json()["cancel_asked"] is True
    await trading.orders.tick(trading.account)
    story = (await trader.get(path)).json()
    assert (story["order"]["state"], story["order"]["legs"][0]["filled"]) == ("cancelled", "0")
    assert story["events"][-1]["state"] == "cancelled"
    assert (await trader.post(path + "/cancel")).status_code == 409
    assert (await trader.post(path + "/approve")).status_code == 409
    assert (await trader.post(path + "/decline")).status_code == 409
    for missing in ("cancel", "approve", "decline"):
        assert (await trader.post(f"/api/v1/orders/qd-none/{missing}")).status_code == 404
    used = (await trader.get(f"/api/v1/risk/usage/{trading.account}")).json()
    assert used["blocked"] == []
    uses = {item["rule"]: item for item in used["uses"]}
    assert (D(uses["daily_loss"]["used"]), uses["orders_per_minute"]["is_count"]) == (D(0), True)
    assert (await trader.get(f"/api/v1/risk/usage/{uuid4()}")).status_code == 404
    await trader.aclose()


async def test_the_owner_sees_until_when_an_order_waits(trading: Trading, clock: SimulatedClock) -> None:
    app, now = create_app(trading.container), clock.now()
    waits = SavedOrder(trading.wish(1), S.WAITING_FOR_OWNER, now, now)
    await SavedOrders(trading.container.database).add(waits)
    person = await trading.container.access.invite("Trader", Role.OWNER)
    async with browser(app) as owner:
        owner.cookies.set("__Host-session", await sign_in(trading.container, person.user_id))
        path = f"/api/v1/orders/{waits.id}"
        seen = (await owner.get(path)).json()["order"]
        assert seen["is_approved"] is False
        assert datetime.fromisoformat(seen["approve_until"]) == now + timedelta(minutes=5)
        for _ in range(2):
            told = (await owner.post(path + "/approve")).json()
            assert (told["is_approved"], told["approve_until"]) == (True, None)


async def test_an_entry_in_parts_is_saved_whole(trading: Trading, settings: Settings) -> None:
    """Another process must know after a restart how much was wanted, and until when."""
    orders, account, clock = trading.orders, trading.account, trading.container.clock
    assert isinstance(clock, SimulatedClock)
    await orders.reconcile(account)
    now = clock.now()
    part = Part(uuid4(), 1, 5, D("101"), now, now + timedelta(minutes=30), 60)
    first = await orders.place(replace(trading.wish(3), intent_id=part.of), entry_id=part.of, part=part)
    assert first.state is S.ACCEPTED, first.reason
    await trading.price("100")
    await trading.hear()
    clock.advance(timedelta(seconds=10))
    await trading.price("100")
    second = replace(part, number=2)
    with pytest.raises(OrderStateError, match="more than the whole"):
        await orders.place(trading.wish(3), entry_id=part.of, part=second)
    again = build_container(settings, clock)
    try:
        store = SavedOrders(again.database)
        (saved,) = await store.of_entry(account, part.of)
        assert (saved.part, saved.units_done) == (part, 3)
        await again.portfolio.save_value(account)
        rest = await orders.place(trading.wish(2), entry_id=part.of, part=second)
        assert rest.state is S.ACCEPTED, rest.reason
        assert [order.part for order in await store.of_entry(account, part.of)] == [part, second]
        assert await store.entries_since(account, STRATEGY, now) == 1
        assert await store.entries_since(account, STRATEGY, now, part.of) == 0
        assert await store.entries_since(account, STRATEGY, now, uuid4()) == 1
        assert await store.of_entry(uuid4(), part.of) == []
    finally:
        await again.close()


async def test_the_usual_volume_comes_from_saved_bars(trading: Trading) -> None:
    market, now = trading.container.engine._parts.market, trading.container.clock.now()
    assert await market.usual_volume(trading.item, now) == []
    calendar, price = trading.container.calendar, D(100)
    days = calendar.sessions(now - timedelta(days=12), now)
    bars = tuple(
        RawBar(d.opens + n * HALF, d.opens + (n + 1) * HALF, price, price, price, price, D(1000 * (n + 1)))
        for d in days
        for n in range((d.closes - d.opens) // HALF)
        if d.opens + (n + 1) * HALF <= now
    )
    series = Series(trading.item, Timeframe.M30, "sample", Adjustment.RAW)
    incoming = Incoming(series, days[0].opens, bars[-1].end, bars, ((b"x", "csv"),))
    await trading.container.history.save(incoming, by=OWNER, accept_reason="made up")
    found = await market.usual_volume(trading.item, now)
    assert {span.start.date() for span in found} == {d.opens.date() for d in days if d.closes < now}
    assert found[1].volume == 2000
    assert (found[1].start, found[1].end) == (days[0].opens + HALF, days[0].opens + 2 * HALF)
