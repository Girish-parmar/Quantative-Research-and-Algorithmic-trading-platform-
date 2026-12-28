"""What only the simulated broker does: bad behaviour on request, costs, expiry and its own files."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from uuid import UUID

import pytest
from broker_contract import ACCOUNT, ACME, EXPIRY, HIGH, LOW, NOW, START, Names, order

from quantdesk.brokers.adapters.simulated import InFile, InMemory, SimulatedBroker, Terms
from quantdesk.brokers.capabilities import reducing
from quantdesk.brokers.errors import BrokerDownError, BrokerLoginError, BrokerRejectedError
from quantdesk.brokers.models import BrokerOrder
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Leg, OrderState, Quote, Side
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right

FUTURE = Instrument(
    UUID(int=20), Kind.FUTURE, "/ESH26", "CME", "USD", D(50), D("0.25"), START, None, None, EXPIRY
)
PUT = Instrument(
    UUID(int=21), Kind.OPTION, OptionName("ACME", EXPIRY, Right.PUT, D(100)).compact, "OPRA", "USD",
    D(100), D("0.01"), START, None, ACME.id, EXPIRY, D(100), Right.PUT,
)  # fmt: skip


class MoreNames(Names):
    async def get(self, instrument_id: UUID) -> Instrument:
        extra = {FUTURE.id: FUTURE, PUT.id: PUT}
        return extra.get(instrument_id) or await super().get(instrument_id)


class Desk:
    def __init__(self, storage: InMemory | InFile | None = None, terms: Terms | None = None) -> None:
        self.clock = SimulatedClock(NOW)
        self.storage = storage or InMemory(D(10_000))
        self.broker = SimulatedBroker(ACCOUNT, self.clock, MoreNames(), self.storage, terms)

    async def quote(
        self, item: Instrument, bid: str | None, ask: str | None, size: int | None = 1000
    ) -> None:
        now, many = self.clock.now(), None if size is None else D(size)
        low, high = (None if price is None else D(price) for price in (bid, ask))
        await self.broker.on_quote(Quote(item.id, low, high, many, many, now, now))

    async def trade(self, item: Instrument, quantity: int, bid: str, ask: str) -> str:
        one = order((item, quantity), limit=ask if quantity > 0 else bid)
        await self.broker.submit(one, one.id)
        await self.quote(item, bid, ask)
        return one.id

    async def cash(self) -> D:
        return (await self.broker.account(ACCOUNT)).cash

    async def equity(self) -> D:
        return (await self.broker.account(ACCOUNT)).equity

    async def held(self) -> dict[UUID | None, tuple[D, D | None]]:
        found = await self.broker.positions(ACCOUNT)
        return {item.instrument_id: (item.quantity, item.average_price) for item in found}


async def test_an_order_waits_for_the_next_price() -> None:
    desk = Desk()
    await desk.quote(ACME, "100", "101")
    one = order((ACME, 1), limit="101")
    await desk.broker.submit(one, one.id)
    assert await desk.held() == {}
    await desk.quote(ACME, "101", "102")  # it moved away
    assert await desk.held() == {}
    await desk.quote(ACME, "99", "100")
    assert await desk.held() == {ACME.id: (D(1), D(100))}


async def test_missing_prices_and_sizes_fill_nothing() -> None:
    desk = Desk()
    one = order((ACME, 1), limit="200")
    await desk.broker.submit(one, one.id)
    await desk.quote(ACME, None, "101")
    await desk.quote(ACME, "102", "101")
    await desk.quote(ACME, "100", "101", None)
    assert await desk.held() == {}


async def test_two_orders_share_the_size_of_one_quote() -> None:
    desk = Desk()
    one, two = order((ACME, 6), limit="101"), order((ACME, 6), limit="101")
    for item in (one, two):
        await desk.broker.submit(item, item.id)
    await desk.quote(ACME, "100", "101", 8)
    assert [f.quantity for f in await desk.broker.fills(ACCOUNT, NOW)] == [6, 2]


async def test_a_combined_order_needs_prices_of_the_same_moment_and_whole_units() -> None:
    desk = Desk()
    spread = order((LOW, 2), (HIGH, -4), limit="1.10")
    await desk.broker.submit(spread, spread.id)
    await desk.quote(LOW, "3.00", "3.10")
    assert await desk.held() == {}
    desk.clock.advance(timedelta(seconds=61))
    await desk.quote(HIGH, "1.00", "1.10")
    assert await desk.held() == {}
    await desk.quote(LOW, "3.10", "3.20")  # one unit costs 1.20
    assert await desk.held() == {}
    await desk.quote(HIGH, "1.00", "1.10", 3)
    await desk.quote(LOW, "3.00", "3.10")  # one unit costs 1.10, and the size is enough for one unit
    assert await desk.held() == {LOW.id: (D(1), D("3.10")), HIGH.id: (D(-2), D("1.00"))}
    assert await desk.cash() == 10_000 - 310 + 200


async def test_average_price_and_cash() -> None:
    desk = Desk()
    await desk.trade(ACME, 10, "99", "100")
    await desk.trade(ACME, 10, "109", "110")
    assert await desk.held() == {ACME.id: (D(20), D(105))}
    await desk.trade(ACME, -5, "120", "121")
    assert await desk.held() == {ACME.id: (D(15), D(105))}
    assert await desk.cash() == 10_000 - 1000 - 1100 + 600
    assert await desk.equity() == D(8500) + 15 * D("120.5")
    await desk.trade(ACME, -20, "120", "121")
    assert await desk.held() == {ACME.id: (D(-5), D(120))}


async def test_a_future_pays_its_profit_when_it_is_closed() -> None:
    desk = Desk()
    await desk.trade(FUTURE, 2, "99.75", "100.00")
    assert await desk.cash() == 10_000
    await desk.quote(FUTURE, "109.75", "110.25")
    assert await desk.equity() == 10_000 + 2 * 50 * 10
    await desk.trade(FUTURE, -1, "110.00", "110.25")
    assert await desk.cash() == 10_500
    await desk.trade(FUTURE, -2, "110.00", "110.25")
    assert await desk.held() == {FUTURE.id: (D(-1), D(110))}
    await desk.trade(FUTURE, 1, "111.75", "112.00")
    assert await desk.cash() == 11_000 - 100


async def test_money_that_is_not_there() -> None:
    desk = Desk()
    much = order((ACME, 101), limit="100")
    with pytest.raises(BrokerRejectedError, match="buying power"):
        await desk.broker.submit(much, much.id)
    sale = order((ACME, -101), limit="100")
    await desk.broker.submit(sale, sale.id)
    spread = order((LOW, 100), (HIGH, -100), limit="1.10")
    with pytest.raises(BrokerRejectedError, match="buying power"):
        await desk.broker.submit(spread, spread.id)


class Costly:
    async def price(self, item: Instrument, side: Side, quantity: D, quote: Quote) -> D | None:
        if quote.ask is None or quote.bid is None or quantity > 50:
            return None
        return quote.ask + D("0.05") if side is Side.BUY else quote.bid - D("0.05")

    async def fees(self, item: Instrument, side: Side, quantity: D, price: D, at: datetime) -> D | None:
        return D("1.25") if side is Side.BUY else None


async def test_worse_prices_and_fees() -> None:
    desk = Desk(terms=Costly())
    one = order((ACME, 10), limit="100")
    await desk.broker.submit(one, one.id)
    await desk.quote(ACME, "99", "100")  # with the extra it would be beyond the limit
    assert await desk.held() == {}
    await desk.quote(ACME, "98", "99")
    assert await desk.cash() == D(10_000) - D("990.50") - D("1.25")
    big = order((ACME, -60), limit="90")
    await desk.broker.submit(big, big.id)
    await desk.quote(ACME, "98", "99")
    assert len(await desk.broker.fills(ACCOUNT, NOW)) == 1
    small = order((ACME, -10), limit="90")
    await desk.broker.submit(small, small.id)
    await desk.quote(ACME, "98", "99")
    assert (await desk.broker.fills(ACCOUNT, NOW))[-1].fees is None


async def test_repeated_reversed_and_late_messages() -> None:
    desk = Desk()
    await desk.trade(ACME, 1, "99", "100")
    last, plain = await desk.broker.waiting(ACCOUNT, 0)
    assert [item.order.state for item in plain] == [OrderState.ACCEPTED, OrderState.FILLED]
    assert await desk.broker.waiting(ACCOUNT, last) == (last, [])
    desk.broker.faults.deliver = lambda found: [*reversed(found), *found]
    _, strange = await desk.broker.waiting(ACCOUNT, 0)
    assert strange == [plain[1], plain[0], *plain]
    desk.broker.faults.late = timedelta(seconds=10)
    assert await desk.broker.waiting(ACCOUNT, 0) == (0, [])
    desk.clock.advance(timedelta(seconds=10))
    assert len((await desk.broker.waiting(ACCOUNT, 0))[1]) == 4


async def test_messages_keep_coming_while_someone_listens() -> None:
    desk = Desk()
    stream = desk.broker.updates(ACCOUNT)
    assert await anext(stream) is None
    waiting = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    one = order((ACME, 1), limit="101")
    await desk.broker.submit(one, one.id)
    update = await asyncio.wait_for(waiting, 5)
    assert update is not None
    assert update.order.client_order_id == one.id
    desk.broker.faults.down = True
    with pytest.raises(BrokerDownError):
        await anext(stream)


async def test_orders_are_for_one_day() -> None:
    desk = Desk()
    one, two = order((ACME, 1), limit="90"), order((ACME, 1), limit="90")
    await desk.broker.submit(one, one.id)
    await desk.broker.end_day()
    found = await desk.broker.find(one.id)
    assert found is not None
    assert found.state is OrderState.EXPIRED
    await desk.broker.submit(two, two.id)
    desk.clock.advance(timedelta(hours=13, minutes=59))  # five hours behind: still the same day
    assert len(await desk.broker.open_orders(ACCOUNT)) == 1
    desk.clock.advance(timedelta(minutes=1))
    assert await desk.broker.open_orders(ACCOUNT) == []
    desk.clock.advance(timedelta(days=31))
    assert await desk.broker.find(one.id) is None
    assert await desk.broker.waiting(ACCOUNT, 0) == (0, [])


@pytest.mark.parametrize(
    ("item", "quantity", "price", "shares", "paid"),
    [
        (LOW, 1, "110", 100, 10_000),
        (LOW, -1, "110", -100, -10_000),
        (PUT, -1, "90", 100, 10_000),
        (PUT, 1, "90", -100, -10_000),
        (LOW, 1, "100", 0, 0),
        (PUT, 1, "110", 0, 0),
    ],
)
async def test_expiry(item: Instrument, quantity: int, price: str, shares: int, paid: int) -> None:
    desk = Desk()
    await desk.trade(item, quantity, "1.00", "1.00")
    before = await desk.cash()
    last, _ = await desk.broker.waiting(ACCOUNT, 0)
    await desk.broker.settle(item.id, D(price))
    assert await desk.held() == ({ACME.id: (D(shares), D(100))} if shares else {})
    assert before - await desk.cash() == paid
    assert await desk.broker.waiting(ACCOUNT, last) == (last, [])  # it must be asked for
    await desk.broker.settle(item.id, D(price))
    assert before - await desk.cash() == paid


async def test_only_an_option_can_be_settled() -> None:
    with pytest.raises(ValueError, match="not an option"):
        await Desk().broker.settle(ACME.id, D(1))


async def test_an_ended_order_cannot_be_changed() -> None:
    desk = Desk()
    name = await desk.trade(ACME, 1, "99", "100")
    with pytest.raises(BrokerRejectedError, match="has ended"):
        await desk.broker.replace(name, D(99))
    one = order((ACME, 1), limit="90")
    await desk.broker.submit(one, one.id)
    for wrong in ("0", "NaN"):
        with pytest.raises(BrokerRejectedError):
            await desk.broker.replace(one.id, D(wrong))


async def test_the_same_reduction_is_not_done_twice() -> None:
    desk = Desk()
    await desk.trade(ACME, -10, "100", "101")
    first = await desk.broker.reduce_position(ACCOUNT, ACME.id, D(4), D(90), "qd-r")
    assert await desk.broker.reduce_position(ACCOUNT, ACME.id, D(4), D(90), "qd-r") == first
    (waiting,) = await desk.broker.open_orders(ACCOUNT)
    assert (waiting.legs[0].side, waiting.legs[0].quantity) == (Side.BUY, D(4))


def test_reducing_counts_only_what_is_still_leaving() -> None:
    def waiting(side: Side, done: int, state: OrderState = OrderState.PARTLY_FILLED) -> BrokerOrder:
        leg = Leg(ACME.id, side, D(10), opens_position=False)
        return BrokerOrder("o", "b", (leg,), D(1), state, (D(done),), NOW)

    assert reducing(D(20), [waiting(Side.SELL, 4)], ACME.id, D(50)) == (Side.SELL, D(14))
    assert reducing(D(20), [waiting(Side.BUY, 4)], ACME.id, D(50)) == (Side.SELL, D(20))
    assert reducing(D(20), [waiting(Side.SELL, 4)], LOW.id, D(5)) == (Side.SELL, D(5))
    ended = waiting(Side.SELL, 4, OrderState.CANCELLED)
    assert reducing(D(20), [ended], ACME.id, D(50)) == (Side.SELL, D(20))


async def test_the_file_outlives_the_process(tmp_path: Path) -> None:
    path = tmp_path / "new" / "account.json"
    storage = InFile(path)
    with pytest.raises(BrokerDownError):
        await Desk(storage).cash()
    storage.create(D(5000))
    first = Desk(storage)
    await first.trade(ACME, 10, "99", "100")
    storage.create(D(9))  # it exists, so nothing is reset
    second = Desk(InFile(path))
    assert await second.cash() == 4000
    assert await second.held() == {ACME.id: (D(10), D(100))}
    orders = [order((ACME, 1), limit="50") for _ in range(10)]
    await asyncio.gather(*(desk.broker.submit(o, o.id) for o in orders for desk in (first, second)))
    assert len(await second.broker.open_orders(ACCOUNT)) == 10
    path.write_text("{")
    with pytest.raises(BrokerDownError):  # never an empty account
        await second.cash()
    path.unlink()
    with pytest.raises(BrokerLoginError):
        await second.cash()


async def test_an_error_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    storage = InFile(tmp_path / "a.json")
    storage.create(D(1))
    with pytest.raises(RuntimeError):
        async with storage.change() as books:
            books.cash = D(2)
            raise RuntimeError
    async with storage.change() as books:
        assert books.cash == 1


async def test_two_processes_take_turns_with_the_file(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    InFile(path).create(D(0))

    async def add() -> None:
        async with InFile(path).change() as books:
            before = books.cash
            await asyncio.sleep(0.02)
            books.cash = before + 1

    await asyncio.gather(*(add() for _ in range(5)))
    async with InFile(path).change() as books:
        assert books.cash == 5
