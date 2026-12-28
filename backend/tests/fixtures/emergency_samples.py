"""A watchdog with a database, a broker, an alarm and a disk that a test can break."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from uuid import UUID, uuid4

from order_samples import ACCOUNT, ACME, NOW, OTHER
from risk_samples import option

from quantdesk.brokers.adapters.simulated import InMemory, SimulatedBroker
from quantdesk.brokers.models import BrokerOrder
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Leg, Mode, OrderIntent, Quote, Side
from quantdesk.core.ids import client_order_id
from quantdesk.emergency.models import Contact, Event, Known, Level, Local, Pace, Standing
from quantdesk.emergency.repository import Files
from quantdesk.emergency.watchdog import Watchdog, WatchdogParts, raised
from quantdesk.instruments.models import Instrument, Right

SECOND = timedelta(seconds=1)
LOW, HIGH = option(Right.PUT, 90, ACME), option(Right.PUT, 95, ACME)
CALL = option(Right.CALL, 110, ACME)
PACE = Pace(D("0.02"), D("0.10"))
CONTACT = Contact("+1 555 0100", "https://broker.example")


class Book:
    def __init__(self, *items: Instrument) -> None:
        self.items = {item.id: item for item in items}

    async def get(self, instrument_id: UUID) -> Instrument:
        return self.items[instrument_id]

    async def symbol(self, instrument_id: UUID) -> str:
        return self.items[instrument_id].symbol

    async def find(self, symbol: str) -> Instrument | None:
        return next((item for item in self.items.values() if item.symbol == symbol), None)


BOOK = Book(ACME, OTHER, LOW, HIGH, CALL)


class Database:
    def __init__(self, clock: SimulatedClock) -> None:
        self.clock = clock
        self.down = False
        self.events: list[Event] = []
        self.accounts = [Known(ACCOUNT, "simulated", {"cash": "1"}, BOOK, NOW, CONTACT)]
        self.signs = {ACCOUNT: clock.now()}
        self.locked: list[UUID] = []

    def _answer(self) -> None:
        if self.down:
            raise OSError("no database")

    async def known(self) -> Sequence[Known]:
        self._answer()
        return [item for item in self.accounts if item.account_id not in self.locked]

    async def standings(self) -> Mapping[UUID, Standing]:
        self._answer()
        return {
            e.account_id: Standing(e.account_id, e.level, e.text, e.source, e.at, e.id)
            for e in self.events
            if e.level is not None
        }

    async def beats(self) -> Mapping[UUID, datetime]:
        self._answer()
        return self.signs

    async def save(self, event: Event) -> None:
        self._answer()
        if event.id not in {item.id for item in self.events}:
            self.events.append(event)

    async def lock(self, account_id: UUID) -> None:
        self._answer()
        self.locked.append(account_id)

    def press(self, level: Level, text: str = "pressed") -> None:
        self.events.append(Event(uuid4(), ACCOUNT, self.clock.now(), "app", text, level, uuid4()))

    @property
    def level(self) -> Level | None:
        return next((e.level for e in reversed(self.events) if e.level is not None), None)


@dataclass
class Memory:
    kept: list[Known] = field(default_factory=list)

    def load(self) -> Sequence[Known]:
        return list(self.kept)

    def keep(self, known: Sequence[Known]) -> None:
        self.kept = list(known)

    def forget(self, account_id: UUID) -> None:
        self.kept = [item for item in self.kept if item.account_id != account_id]


class Told:
    def __init__(self) -> None:
        self.texts: list[tuple[str, str]] = []

    async def tell(self, code: str, title: str, text: str) -> None:
        self.texts.append((code, f"{title}: {text}"))


class Hours:
    is_open_now = True

    def is_open(self, now: datetime) -> bool:
        return self.is_open_now


@dataclass(frozen=True)
class Order:
    intent: OrderIntent
    decision_id: UUID = field(default_factory=uuid4)
    seal: bytes = b""

    @property
    def id(self) -> str:
        return client_order_id(self.intent.intent_id)


class Post:
    """A broker account that already has positions, and the watchdog next to it."""

    def __init__(
        self, directory: Path, clock: SimulatedClock | None = None, broker: SimulatedBroker | None = None
    ) -> None:
        self.clock = clock or SimulatedClock(NOW)
        self.broker = broker or SimulatedBroker(ACCOUNT, self.clock, BOOK, InMemory(D(100_000)))
        self.files, self.memory = Files(directory), Memory()
        self.database, self.told, self.hours = Database(self.clock), Told(), Hours()
        self.reached: list[Known] = []
        self.prices: dict[UUID, str] = {}
        self.size = 10_000
        self.trader_lives = True
        self.wake()

    def wake(self) -> None:
        """A new process: only what is on the disk is known."""
        self.watchdog = Watchdog(
            WatchdogParts(
                self.files, self.memory, self.database, self.reach, self.told, self.hours, self.clock, PACE
            )
        )

    async def reach(self, known: Known) -> BrokerPort:
        self.reached.append(known)
        return self.broker

    async def hold(self, **quantities: int) -> None:
        names = {"acme": ACME, "other": OTHER, "low": LOW, "high": HIGH, "call": CALL}
        async with self.broker._storage.change() as books:
            for name, quantity in quantities.items():
                if quantity:
                    books.held[names[name].id] = (D(quantity), D(1))

    async def price(self, item: Instrument, middle: str) -> None:
        self.prices[item.id] = middle
        now, cent, many = self.clock.now(), D("0.01"), D(self.size)
        quote = Quote(item.id, D(middle) - cent, D(middle) + cent, many, many, now, now)
        down, self.broker.faults.down = self.broker.faults.down, False  # the market goes on
        await self.broker.on_quote(quote)
        self.broker.faults.down = down

    async def place(self, item: Instrument, quantity: int, limit: str) -> str:
        """An order of the trading process."""
        side = Side.BUY if quantity > 0 else Side.SELL
        leg = Leg(item.id, side, D(abs(quantity)), opens_position=quantity > 0)
        intent = OrderIntent(
            uuid4(), ACCOUNT, uuid4(), Mode.PAPER, (leg,), D(limit), "entry", self.clock.now(), "t"
        )
        order = Order(intent)
        await self.broker.submit(order, order.id)
        return order.id

    async def seconds(self, count: int, *, prices: bool = True) -> None:
        """Every second the watchdog looks, and new prices arrive."""
        for _ in range(count):
            self.clock.advance(SECOND)
            if self.trader_lives:
                self.database.signs[ACCOUNT] = self.clock.now()
            if prices:
                for item in BOOK.items.values():
                    if item.id in self.prices:
                        await self.price(item, self.prices[item.id])
            await self.watchdog.look()

    async def held(self) -> dict[str, D]:
        return {item.symbol: item.quantity for item in await self.broker.positions(ACCOUNT)}

    async def orders(self) -> list[BrokerOrder]:
        return list(await self.broker.open_orders(ACCOUNT))

    async def every_order(self) -> list[BrokerOrder]:
        async with self.broker._storage.change() as books:
            return [*books.ended.values(), *books.open.values()]

    def raise_here(self, level: Level, text: str = "by hand") -> Local:
        event = Event(uuid4(), ACCOUNT, self.clock.now(), "command line", text, level)
        return self.files.change(ACCOUNT, lambda now: raised(now, event))

    def local(self) -> Local:
        return self.files.read(ACCOUNT)

    @property
    def said(self) -> str:
        return "\n".join(event.text for event in self.database.events)
