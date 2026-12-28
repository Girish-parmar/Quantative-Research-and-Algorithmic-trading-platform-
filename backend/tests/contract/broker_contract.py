"""What every broker adapter must do. Each adapter has a `Bench` that plays the market for it."""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest

from quantdesk.brokers.errors import BrokerDownError, BrokerRejectedError
from quantdesk.brokers.models import BrokerUpdate
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Leg, Mode, OrderIntent, OrderState, Side
from quantdesk.core.ids import client_order_id
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
ACCOUNT = UUID(int=1)
EXPIRY = date(2026, 3, 20)
ACME = Instrument(UUID(int=11), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), START)
OTHER = Instrument(UUID(int=12), Kind.SHARE, "OTHR", "NYSE", "USD", D(1), D("0.01"), START)


def _option(number: int, strike: int) -> Instrument:
    name = OptionName("ACME", EXPIRY, Right.CALL, D(strike))
    return Instrument(
        UUID(int=number), Kind.OPTION, name.compact, "OPRA", "USD", D(100), D("0.01"), START, None, ACME.id,
        EXPIRY, D(strike), Right.CALL,
    )  # fmt: skip


LOW, HIGH = _option(13, 100), _option(14, 105)
ITEMS = {item.id: item for item in (ACME, OTHER, LOW, HIGH)}


class Names:
    """Our instruments, by the symbol that a broker uses."""

    async def get(self, instrument_id: UUID) -> Instrument:
        return ITEMS[instrument_id]

    async def symbol(self, instrument_id: UUID) -> str:
        return ITEMS[instrument_id].symbol

    async def find(self, symbol: str) -> Instrument | None:
        return next((item for item in ITEMS.values() if item.symbol == symbol), None)


@dataclass(frozen=True)
class Order:
    """Stands for an order that passed the risk check."""

    intent: OrderIntent
    decision_id: UUID
    seal: bytes = b"approved"

    @property
    def id(self) -> str:
        return client_order_id(self.intent.intent_id)


def order(
    *legs: tuple[Instrument, int], limit: str | None = "100", mode: Mode = Mode.PAPER, account: UUID = ACCOUNT
) -> Order:
    parts = tuple(
        Leg(item.id, Side.BUY if quantity > 0 else Side.SELL, D(abs(quantity)), opens_position=True)
        for item, quantity in legs
    )
    price = None if limit is None else D(limit)
    return Order(OrderIntent(uuid4(), account, uuid4(), mode, parts, price, "entry", NOW, "trace"), uuid4())


class Bench(ABC):
    """An adapter and the market around it."""

    broker: BrokerPort
    clock: SimulatedClock

    @abstractmethod
    async def quote(self, item: Instrument, bid: str, ask: str, size: int = 1_000) -> None:
        """New prices. Orders that fit are filled, up to the size."""

    @abstractmethod
    async def lose_next_reply(self) -> None:
        """The broker gets the next order, but its answer is lost."""

    @abstractmethod
    async def reject_next(self, reason: str) -> None: ...

    @abstractmethod
    async def go_down(self) -> None: ...

    @abstractmethod
    async def come_back(self) -> None: ...

    async def messages(self, count: int) -> list[BrokerUpdate]:
        """All messages from the beginning, until there are this many."""
        found = []
        async with asyncio.timeout(5):
            stream = self.broker.updates(ACCOUNT)
            try:
                assert await anext(stream) is None  # connected
                async for update in stream:
                    if update is None:
                        continue
                    found.append(update)
                    if len(found) >= count:
                        break
            finally:
                await stream.aclose()
        return found

    async def held(self) -> dict[UUID | None, D]:
        return {item.instrument_id: item.quantity for item in await self.broker.positions(ACCOUNT)}


class BrokerContract:
    """Inherit from this and give a fixture `bench`."""

    async def test_an_order_is_accepted_and_can_be_found(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        one = order((ACME, 10), limit="99")
        sent = await bench.broker.submit(one, one.id)
        assert sent.client_order_id == one.id
        assert sent.broker_order_id
        found = await bench.broker.find(one.id)
        assert found is not None
        assert (found.state, found.limit_price, found.filled) == (OrderState.ACCEPTED, D(99), (D(0),))
        assert [(leg.instrument_id, leg.side, leg.quantity) for leg in found.legs] == [
            (ACME.id, Side.BUY, D(10))
        ]
        assert [item.client_order_id for item in await bench.broker.open_orders(ACCOUNT)] == [one.id]
        assert await bench.broker.find("qd-nothing") is None

    async def test_the_same_id_never_makes_a_second_order(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        one = order((ACME, 10), limit="99")
        first = await bench.broker.submit(one, one.id)
        try:
            again = await bench.broker.submit(one, one.id)
        except BrokerRejectedError:
            pass
        else:
            assert again.broker_order_id == first.broker_order_id
        assert len(await bench.broker.open_orders(ACCOUNT)) == 1

    async def test_a_fill_changes_position_and_cash(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        before = await bench.broker.account(ACCOUNT)
        one = order((ACME, 10), limit="101")
        await bench.broker.submit(one, one.id)
        await bench.quote(ACME, "100", "101")
        found = await bench.broker.find(one.id)
        assert found is not None
        assert (found.state, found.filled, found.is_open) == (OrderState.FILLED, (D(10),), False)
        assert await bench.held() == {ACME.id: D(10)}
        after = await bench.broker.account(ACCOUNT)
        assert before.cash - after.cash >= 1000
        assert (after.currency, after.trading_blocked) == ("USD", False)
        fills = await bench.broker.fills(ACCOUNT, NOW - timedelta(days=1))
        assert [(f.client_order_id, f.instrument_id, f.side, f.quantity) for f in fills] == [
            (one.id, ACME.id, Side.BUY, D(10))
        ]
        assert fills[0].price <= 101
        assert await bench.broker.fills(ACCOUNT, bench.clock.now() + timedelta(days=1)) == []

    async def test_partial_fills_come_one_by_one_with_their_own_ids(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101", 4)
        one = order((ACME, 10), limit="101")
        await bench.broker.submit(one, one.id)
        await bench.quote(ACME, "100", "101", 4)
        found = await bench.broker.find(one.id)
        assert found is not None
        assert found.state is OrderState.PARTLY_FILLED
        while found is not None and found.is_open:
            await bench.quote(ACME, "100", "101", 4)
            found = await bench.broker.find(one.id)
        fills = await bench.broker.fills(ACCOUNT, NOW - timedelta(days=1))
        assert len(fills) >= 3
        assert sum(fill.quantity for fill in fills) == 10
        assert len({fill.broker_fill_id for fill in fills}) == len(fills)
        updates = [item for item in await bench.messages(1 + len(fills)) if item.fill]
        assert {item.fill.broker_fill_id for item in updates if item.fill} <= {
            f.broker_fill_id for f in fills
        }

    async def test_a_refusal_is_clear_and_leaves_no_order(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        await bench.reject_next("not enough buying power")
        one = order((ACME, 10), limit="99")
        with pytest.raises(BrokerRejectedError, match="buying power"):
            await bench.broker.submit(one, one.id)
        assert await bench.broker.open_orders(ACCOUNT) == []

    async def test_a_lost_reply_is_not_a_refusal_and_the_order_is_found(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        await bench.lose_next_reply()
        one = order((ACME, 10), limit="99")
        with pytest.raises(BrokerDownError):
            await bench.broker.submit(one, one.id)
        found = await bench.broker.find(one.id)
        assert found is not None
        assert found.state is OrderState.ACCEPTED

    async def test_a_broker_that_is_down_never_says_that_an_order_is_missing(self, bench: Bench) -> None:
        await bench.go_down()
        with pytest.raises(BrokerDownError):
            await bench.broker.find("qd-1")
        with pytest.raises(BrokerDownError):
            await bench.broker.positions(ACCOUNT)
        await bench.come_back()
        assert await bench.broker.find("qd-1") is None

    async def test_cancel(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        one, two = order((ACME, 10), limit="99"), order((ACME, 5), limit="98")
        for item in (one, two):
            await bench.broker.submit(item, item.id)
        await bench.broker.cancel(one.id)
        found = await bench.broker.find(one.id)
        assert found is not None
        assert found.state is OrderState.CANCELLED
        await bench.broker.cancel(one.id)  # it has ended already
        await bench.broker.cancel_all(ACCOUNT)
        assert await bench.broker.open_orders(ACCOUNT) == []

    async def test_replace_changes_only_the_price(self, bench: Bench) -> None:
        if not (await bench.broker.capabilities(ACCOUNT)).can_replace:
            with pytest.raises(BrokerRejectedError):
                await bench.broker.replace("qd-1", D("99.50"))
            return
        await bench.quote(ACME, "100", "101")
        one = order((ACME, 10), limit="99")
        await bench.broker.submit(one, one.id)
        await bench.broker.replace(one.id, D("99.50"))
        found = await bench.broker.find(one.id)
        assert found is not None
        assert (found.limit_price, found.legs[0].quantity, found.is_open) == (D("99.50"), D(10), True)
        assert len(await bench.broker.open_orders(ACCOUNT)) == 1

    async def test_reducing_never_goes_through_zero(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        one = order((ACME, 10), limit="101")
        await bench.broker.submit(one, one.id)
        await bench.quote(ACME, "100", "101")
        with pytest.raises(BrokerRejectedError):
            await bench.broker.reduce_position(ACCOUNT, OTHER.id, D(5), D(100), "qd-none")
        (held,) = await bench.broker.positions(ACCOUNT)
        assert held.price is not None, "Without a price the watchdog cannot close it."
        assert D(100) <= held.price <= D(101)
        await bench.broker.reduce_position(ACCOUNT, ACME.id, D(6), D(105), "qd-less")
        (waiting,) = await bench.broker.open_orders(ACCOUNT)
        assert (waiting.legs[0].side, waiting.legs[0].quantity) == (Side.SELL, D(6))
        # six are on their way out already, so only four are left to sell
        await bench.broker.reduce_position(ACCOUNT, ACME.id, D(50), D(105), "qd-rest")
        rest = await bench.broker.find("qd-rest")
        assert rest is not None
        assert rest.legs[0].quantity == 4
        with pytest.raises(BrokerRejectedError):
            await bench.broker.reduce_position(ACCOUNT, ACME.id, D(1), D(105), "qd-more")
        await bench.quote(ACME, "105", "106")
        await bench.quote(ACME, "105", "106")
        assert await bench.held() == {}

    async def test_a_combined_order_fills_all_legs_together(self, bench: Bench) -> None:
        if (await bench.broker.capabilities(ACCOUNT)).most_legs < 2:
            pytest.skip("this broker has no combined orders")
        await bench.quote(LOW, "3.00", "3.10", 50)
        await bench.quote(HIGH, "1.00", "1.10", 50)
        spread = order((LOW, 2), (HIGH, -2), limit="2.10")
        await bench.broker.submit(spread, spread.id)
        await bench.quote(LOW, "3.00", "3.10", 50)
        assert await bench.held() == {LOW.id: D(2), HIGH.id: D(-2)}
        found = await bench.broker.find(spread.id)
        assert found is not None
        assert found.filled == (D(2), D(2))
        fills = await bench.broker.fills(ACCOUNT, NOW - timedelta(days=1))
        assert {(f.instrument_id, f.side) for f in fills} == {(LOW.id, Side.BUY), (HIGH.id, Side.SELL)}

    async def test_what_is_never_sent(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        for wrong in (
            order((ACME, 1), limit=None),
            order((ACME, 1), limit="0"),
            order((ACME, 1), mode=Mode.LIVE),
            order((ACME, 1), account=UUID(int=2)),
        ):
            with pytest.raises(BrokerRejectedError):
                await bench.broker.submit(wrong, wrong.id)
        for account in (UUID(int=2),):
            with pytest.raises(BrokerRejectedError):
                await bench.broker.positions(account)
        assert await bench.broker.open_orders(ACCOUNT) == []

    async def test_messages_tell_the_whole_story(self, bench: Bench) -> None:
        await bench.quote(ACME, "100", "101")
        one = order((ACME, 10), limit="101")
        await bench.broker.submit(one, one.id)
        await bench.quote(ACME, "100", "101")
        found = await bench.messages(2)
        assert len({item.event_id for item in found}) == len(found)
        assert found[-1].order.state is OrderState.FILLED
        (fill,) = [item.fill for item in found if item.fill]
        assert (fill.client_order_id, fill.quantity) == (one.id, D(10))
