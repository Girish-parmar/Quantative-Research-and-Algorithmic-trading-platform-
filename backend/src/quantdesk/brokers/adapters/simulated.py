"""A broker made of code, for backtests and paper trading.

It keeps its own books, apart from our database, as a real broker does. So our records can be compared
with it, and the watchdog can reach it while the database is down. Orders are filled only by a price that
arrives after them, at the other side of the spread or worse, and never beyond the size that was offered.
"""

import asyncio
import fcntl
import os
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import takewhile
from math import gcd
from pathlib import Path
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from quantdesk.brokers.capabilities import Capabilities, reducing, refuse_impossible
from quantdesk.brokers.errors import BrokerDownError, BrokerLoginError, BrokerRejectedError
from quantdesk.brokers.models import (
    BrokerAccount,
    BrokerOrder,
    BrokerPosition,
    BrokerUpdate,
    Submission,
    signed,
)
from quantdesk.brokers.ports import Approved, InstrumentBook
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Fill, Leg, Mode, OrderState, Quote, Side
from quantdesk.instruments.models import Instrument, Kind, Right

_NEW_YORK = ZoneInfo("America/New_York")
_ZERO = Decimal(0)
_KEPT = timedelta(days=30)
_SAME_MOMENT = timedelta(seconds=60)
"""The prices of the legs of a combined order may be this far apart (my choice)."""
_PAUSE = 0.2
_CAN = Capabilities(
    kinds=frozenset(Kind),
    most_legs=4,
    can_replace=True,
    can_short=True,
    longest_client_id=64,
    notes=("Simulated: no real order is ever sent.",),
)


class Terms(Protocol):
    """What a trade costs beyond the shown price."""

    async def price(self, item: Instrument, side: Side, quantity: Decimal, quote: Quote) -> Decimal | None:
        """None if nothing can be traded at this quote."""

    async def fees(
        self, item: Instrument, side: Side, quantity: Decimal, price: Decimal, at: datetime
    ) -> Decimal | None: ...


class ShownPrice:
    """Buys at the ask and sells at the bid, without fees."""

    async def price(self, item: Instrument, side: Side, quantity: Decimal, quote: Quote) -> Decimal | None:
        return quote.ask if side is Side.BUY else quote.bid

    async def fees(
        self, item: Instrument, side: Side, quantity: Decimal, price: Decimal, at: datetime
    ) -> Decimal | None:
        return _ZERO


@dataclass(slots=True)
class Books:
    """Everything that this broker knows."""

    cash: Decimal
    number: int = 0
    held: dict[UUID, tuple[Decimal, Decimal]] = field(default_factory=dict)
    """Quantity and average price."""
    prices: dict[UUID, Decimal] = field(default_factory=dict)
    open: dict[str, BrokerOrder] = field(default_factory=dict)
    ended: dict[str, BrokerOrder] = field(default_factory=dict)
    updates: list[BrokerUpdate] = field(default_factory=list)

    def next_id(self, kind: str) -> str:
        self.number += 1
        return f"sim-{kind}-{self.number}"

    def order(self, client_order_id: str) -> BrokerOrder | None:
        return self.open.get(client_order_id) or self.ended.get(client_order_id)

    def tell(self, order: BrokerOrder, fill: Fill | None = None) -> None:
        self.open.pop(order.client_order_id, None)
        (self.open if order.is_open else self.ended)[order.client_order_id] = order
        self.updates.append(BrokerUpdate(self.next_id("event"), order, fill))


_FORMAT = TypeAdapter(Books)


class Storage(Protocol):
    def change(self) -> AbstractAsyncContextManager[Books]:
        """One change at a time. It is kept only if no error happens."""


class InMemory:
    """For a backtest."""

    def __init__(self, cash: Decimal) -> None:
        self._books = Books(cash)
        self._turn = asyncio.Lock()

    @asynccontextmanager
    async def change(self) -> AsyncIterator[Books]:
        async with self._turn:
            yield self._books


class InFile:
    """For paper trading. Several processes may use it, and it does not need the database."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def create(self, cash: Decimal) -> None:
        """Does nothing if the account exists: its money and positions are never reset."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write(Books(cash))

    @asynccontextmanager
    async def change(self) -> AsyncIterator[Books]:
        try:
            handle = await asyncio.to_thread(self._lock)
        except OSError as error:
            raise BrokerDownError("The simulated broker cannot reach its files.") from error
        try:
            books = self._read()
            before = _FORMAT.dump_json(books)
            yield books
            if _FORMAT.dump_json(books) != before:
                self._write(books)
        finally:
            os.close(handle)  # this also gives the lock back

    def _lock(self) -> int:
        handle = os.open(self._path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def _read(self) -> Books:
        try:
            return _FORMAT.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            raise BrokerLoginError(
                "There is no simulated account with this ID.", action="Connect it first."
            ) from None
        except (OSError, ValidationError) as error:
            raise BrokerDownError("The file of the simulated broker cannot be read.") from error

    def _write(self, books: Books) -> None:
        """All or nothing, also if the computer stops in the middle."""
        new = self._path.with_suffix(".new")
        with new.open("wb") as file:
            file.write(_FORMAT.dump_json(books))
            file.flush()
            os.fsync(file.fileno())
        new.replace(self._path)


@dataclass(slots=True)
class Faults:
    """Lets a test make this broker behave badly."""

    refuse: str = ""
    """The next order is refused with this reason."""
    lose_reply: bool = False
    """The next order arrives, but its answer does not."""
    down: bool = False
    late: timedelta = timedelta(0)
    """Messages come this much later."""
    deliver: Callable[[list[BrokerUpdate]], list[BrokerUpdate]] = list
    """Changes a group of messages: repeats them or turns their order around."""


class SimulatedBroker:
    def __init__(
        self,
        account_id: UUID,
        clock: Clock,
        items: InstrumentBook,
        storage: Storage,
        terms: Terms | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._account = account_id
        self._clock = clock
        self._items = items
        self._storage = storage
        self._terms = terms or ShownPrice()
        self._sleep = sleep
        self._quotes: dict[UUID, Quote] = {}
        self.faults = Faults()

    async def capabilities(self, account_id: UUID) -> Capabilities:
        self._check(account_id)
        return _CAN

    async def submit(self, order: Approved, client_order_id: str) -> Submission:
        intent = order.intent
        self._check(intent.account_id)
        if intent.mode is Mode.LIVE:
            raise BrokerRejectedError("The simulated broker never takes a live order.")
        return await self._place(intent.legs, intent.limit_price, client_order_id)

    async def _place(self, legs: tuple[Leg, ...], limit: Decimal | None, client_order_id: str) -> Submission:
        items = {leg.instrument_id: await self._items.get(leg.instrument_id) for leg in legs}
        refuse_impossible(_CAN, legs, limit, items, client_order_id)
        if self.faults.refuse:
            reason, self.faults.refuse = self.faults.refuse, ""
            raise BrokerRejectedError(f"The broker refused the order: {reason}.")
        async with self._storage.change() as books:
            self._start_of_day(books)
            order = books.order(client_order_id)
            if order is None:
                self._check_money(books, legs, limit or _ZERO, items)
                order = BrokerOrder(
                    client_order_id,
                    books.next_id("order"),
                    legs,
                    limit,
                    OrderState.ACCEPTED,
                    (_ZERO,) * len(legs),
                    self._clock.now(),
                )
                books.tell(order)
        if self.faults.lose_reply:
            self.faults.lose_reply = False
            raise BrokerDownError("The broker did not answer.")
        return Submission(client_order_id, order.broker_order_id, order.state)

    def _check_money(
        self, books: Books, legs: tuple[Leg, ...], limit: Decimal, items: dict[UUID, Instrument]
    ) -> None:
        first = items[legs[0].instrument_id]
        if first.kind is Kind.FUTURE:
            return
        sign = signed(legs[0].side, Decimal(1)) if len(legs) == 1 else Decimal(1)
        if sign * limit * _units(legs) * first.multiplier > books.cash:
            raise BrokerRejectedError("The broker refused the order: not enough buying power.")

    async def find(self, client_order_id: str) -> BrokerOrder | None:
        async with self._open() as books:
            return books.order(client_order_id)

    async def reduce_position(
        self, account_id: UUID, instrument_id: UUID, quantity: Decimal, limit: Decimal, client_order_id: str
    ) -> Submission:
        async with self._open(account_id) as books:
            order = books.order(client_order_id)
            if order is not None:
                return Submission(client_order_id, order.broker_order_id, order.state)
            held, _ = books.held.get(instrument_id, (_ZERO, _ZERO))
            side, size = reducing(held, books.open.values(), instrument_id, quantity)
        leg = Leg(instrument_id, side, size, opens_position=False)
        return await self._place((leg,), limit, client_order_id)

    async def cancel(self, client_order_id: str) -> None:
        async with self._open() as books:
            order = books.open.get(client_order_id)
            if order is not None:
                self._end(books, order, OrderState.CANCELLED)

    async def cancel_all(self, account_id: UUID) -> None:
        async with self._open(account_id) as books:
            for order in list(books.open.values()):
                self._end(books, order, OrderState.CANCELLED)

    def _end(self, books: Books, order: BrokerOrder, state: OrderState) -> None:
        books.tell(replace(order, state=state, updated_at=self._clock.now()))

    async def replace(self, client_order_id: str, new_limit: Decimal) -> Submission:
        async with self._open() as books:
            order = books.open.get(client_order_id)
            if order is None:
                raise BrokerRejectedError("This order has ended, so its price cannot be changed.")
            if not new_limit.is_finite() or (len(order.legs) == 1 and new_limit <= 0):
                raise BrokerRejectedError("The limit price must be above zero.")
            books.tell(replace(order, limit_price=new_limit, updated_at=self._clock.now()))
            return Submission(client_order_id, order.broker_order_id, order.state)

    async def open_orders(self, account_id: UUID) -> Sequence[BrokerOrder]:
        async with self._open(account_id) as books:
            return list(books.open.values())

    async def positions(self, account_id: UUID) -> Sequence[BrokerPosition]:
        async with self._open(account_id) as books:
            held, prices = dict(books.held), dict(books.prices)
        return [
            BrokerPosition(item, (await self._items.get(item)).symbol, quantity, average, prices.get(item))
            for item, (quantity, average) in held.items()
        ]

    async def account(self, account_id: UUID) -> BrokerAccount:
        async with self._open(account_id) as books:
            cash, held, prices = books.cash, dict(books.held), dict(books.prices)
        equity = cash
        for instrument_id, (quantity, average) in held.items():
            item = await self._items.get(instrument_id)
            price = prices.get(instrument_id, average)
            gain = price - average if item.kind is Kind.FUTURE else price
            equity += quantity * gain * item.multiplier
        return BrokerAccount(account_id, equity, cash, "USD", trading_blocked=False, as_of=self._clock.now())

    async def fills(self, account_id: UUID, since: datetime) -> Sequence[Fill]:
        async with self._open(account_id) as books:
            return [u.fill for u in books.updates if u.fill and u.fill.filled_at >= since]

    async def updates(self, account_id: UUID) -> AsyncGenerator[BrokerUpdate | None]:
        """Starts with the kept messages, so whoever listens must ignore what it knows."""
        last, found = await self.waiting(account_id, 0)
        yield None
        last = 0
        while True:
            last, found = await self.waiting(account_id, last)
            for update in found:
                yield update
            if not found:
                await self._sleep(_PAUSE)

    async def waiting(self, account_id: UUID, last: int) -> tuple[int, list[BrokerUpdate]]:
        """The messages after this number, and the number of the newest one."""
        ready = self._clock.now() - self.faults.late
        async with self._open(account_id) as books:
            new = takewhile(lambda update: _number(update) > last, reversed(books.updates))  # in their order
            found = [update for update in new if update.order.updated_at <= ready][::-1]
        return max([last, *map(_number, found)]), self.faults.deliver(found)

    async def on_quote(self, quote: Quote) -> None:
        """A new price. It fills waiting orders."""
        self._quotes[quote.instrument_id] = quote
        if quote.middle is None:
            return
        async with self._open() as books:
            books.prices[quote.instrument_id] = quote.middle
            for order in list(books.open.values()):
                if any(leg.instrument_id == quote.instrument_id for leg in order.legs):
                    await self._match(books, order)

    async def _match(self, books: Books, order: BrokerOrder) -> None:
        now, whole = self._clock.now(), _units(order.legs)
        ratios = [leg.quantity / whole for leg in order.legs]
        quotes = [self._quotes.get(leg.instrument_id) for leg in order.legs]
        left = whole - order.filled[0] / ratios[0]
        for leg, ratio, quote in zip(order.legs, ratios, quotes, strict=True):
            if quote is None or quote.middle is None or now - quote.quoted_at > _SAME_MOMENT:
                return
            size = quote.ask_size if leg.side is Side.BUY else quote.bid_size
            left = min(left, (size or _ZERO) // ratio)  # an unknown size is not an endless one
        if left <= 0 or order.limit_price is None:
            return
        prices = []
        for leg, ratio, quote in zip(order.legs, ratios, quotes, strict=True):
            item = await self._items.get(leg.instrument_id)
            price = await self._terms.price(item, leg.side, ratio * left, quote) if quote else None
            if price is None or price <= 0:
                return
            prices.append(price)
        if not _fits(order, ratios, prices):
            return
        for place, (ratio, price) in enumerate(zip(ratios, prices, strict=True)):
            order = await self._fill(books, order, place, ratio * left, price)

    async def _fill(
        self, books: Books, order: BrokerOrder, place: int, quantity: Decimal, price: Decimal
    ) -> BrokerOrder:
        leg, now = order.legs[place], self._clock.now()
        item, quote = await self._items.get(leg.instrument_id), self._quotes[leg.instrument_id]
        used = "ask_size" if leg.side is Side.BUY else "bid_size"
        self._quotes[item.id] = replace(quote, **{used: getattr(quote, used) - quantity})
        fees = await self._terms.fees(item, leg.side, quantity, price, now)
        books.cash -= fees or _ZERO
        _move(books, item, signed(leg.side, quantity), price)
        filled = tuple(done + quantity if i == place else done for i, done in enumerate(order.filled))
        whole = all(done == part.quantity for done, part in zip(filled, order.legs, strict=True))
        state = OrderState.FILLED if whole else OrderState.PARTLY_FILLED
        order = replace(order, filled=filled, state=state, updated_at=now)
        name = books.next_id("fill")
        books.tell(order, Fill(name, order.client_order_id, item.id, leg.side, quantity, price, fees, now))
        return order

    async def settle(self, option_id: UUID, price: Decimal) -> None:
        """An option has expired with its share at this price. As at a real broker, no message is sent."""
        item = await self._items.get(option_id)
        if item.strike is None or item.underlying_id is None:
            raise ValueError(f"{item.symbol} is not an option")
        under = await self._items.get(item.underlying_id)
        worth = price - item.strike if item.right is Right.CALL else item.strike - price
        async with self._open() as books:
            quantity, _ = books.held.pop(option_id, (_ZERO, _ZERO))
            books.prices[under.id] = price
            if quantity and worth > 0:
                side = 1 if item.right is Right.CALL else -1
                _move(books, under, quantity * item.multiplier * side, item.strike)

    async def charge(self, amount: Decimal) -> None:
        """What holding costs, such as the fee for borrowed shares. Only a backtest uses it."""
        async with self._open() as books:
            books.cash -= amount

    async def end_day(self) -> None:
        """Every order is for one day."""
        async with self._open() as books:
            for order in list(books.open.values()):
                self._end(books, order, OrderState.EXPIRED)

    async def close(self) -> None:
        """There is no connection to close."""

    def _check(self, account_id: UUID) -> None:
        if account_id != self._account:
            raise BrokerRejectedError("This connection belongs to another account.")
        if self.faults.down:
            raise BrokerDownError("The broker does not answer.")

    @asynccontextmanager
    async def _open(self, account_id: UUID | None = None) -> AsyncIterator[Books]:
        self._check(account_id or self._account)
        async with self._storage.change() as books:
            self._start_of_day(books)
            yield books

    def _start_of_day(self, books: Books) -> None:
        """Ends the orders of an earlier day and forgets what is old."""
        now = self._clock.now()
        today = now.astimezone(_NEW_YORK).date()
        for order in list(books.open.values()):
            if order.updated_at.astimezone(_NEW_YORK).date() < today:
                self._end(books, order, OrderState.EXPIRED)
        if books.updates and books.updates[0].order.updated_at < now - _KEPT:
            books.updates = [u for u in books.updates if u.order.updated_at >= now - _KEPT]
            books.ended = {k: o for k, o in books.ended.items() if o.updated_at >= now - _KEPT}


def _units(legs: tuple[Leg, ...]) -> Decimal:
    """A 2 by 4 spread is two units. The limit price is for one unit."""
    return legs[0].quantity if len(legs) == 1 else Decimal(gcd(*(int(leg.quantity) for leg in legs)))


def _fits(order: BrokerOrder, ratios: list[Decimal], prices: list[Decimal]) -> bool:
    limit = order.limit_price or _ZERO
    if len(prices) == 1:
        return prices[0] <= limit if order.legs[0].side is Side.BUY else prices[0] >= limit
    cost = sum((signed(leg.side, r) * p for leg, r, p in zip(order.legs, ratios, prices, strict=True)), _ZERO)
    return cost <= limit


def _number(update: BrokerUpdate) -> int:
    return int(update.event_id.rpartition("-")[2])


def _move(books: Books, item: Instrument, change: Decimal, price: Decimal) -> None:
    """Position and cash after a trade. The profit of a future is paid when it is closed."""
    held, average = books.held.get(item.id, (_ZERO, _ZERO))
    after = held + change
    closed = min(abs(held), abs(change)) if held * change < 0 else _ZERO
    if item.kind is Kind.FUTURE:
        books.cash += closed * (price - average) * (1 if held > 0 else -1) * item.multiplier
    else:
        books.cash -= change * price * item.multiplier
    if not closed:
        average = (abs(held) * average + abs(change) * price) / abs(after)
    elif held * after < 0:
        average = price
    if after:
        books.held[item.id] = (after, average)
    else:
        books.held.pop(item.id, None)
