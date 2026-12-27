"""An account with a simulated broker, the real risk rules and the real ledger arithmetic, all in memory."""

from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

from risk_samples import facts, limits, share

from quantdesk.brokers.adapters.simulated import InMemory, SimulatedBroker
from quantdesk.brokers.models import BrokerUpdate
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Fill, Leg, Mode, OrderIntent, Purpose, Quote, Side
from quantdesk.execution.models import Span
from quantdesk.instruments.models import Instrument
from quantdesk.market_events.models import MarketEvent
from quantdesk.orders.models import Check, SavedOrder
from quantdesk.orders.repository import OrdersInMemory
from quantdesk.orders.service import OrderParts, OrderService
from quantdesk.portfolio import ledger
from quantdesk.portfolio.errors import LedgerMismatchError
from quantdesk.portfolio.models import (
    Account,
    AccountValue,
    Book,
    Details,
    Holder,
    Kind,
    Lot,
    Mark,
    Saved,
    SavedValue,
    Transaction,
)
from quantdesk.portfolio.service import valued
from quantdesk.risk.models import Decision, Facts, WorkingOrder, scaled
from quantdesk.risk.service import RiskEngine, RiskService

NOW = datetime.fromisoformat("2026-03-02T15:00:00+00:00")
ACCOUNT, STRATEGY = uuid4(), uuid4()
ACME, OTHER = share("ACME"), share("OTHR")
ITEMS = {item.id: item for item in (ACME, OTHER)}


class Names:
    async def get(self, instrument_id: UUID) -> Instrument:
        return ITEMS[instrument_id]

    async def symbol(self, instrument_id: UUID) -> str:
        return ITEMS[instrument_id].symbol

    async def find(self, symbol: str) -> Instrument | None:
        return next((item for item in ITEMS.values() if item.symbol == symbol), None)


class Ledger:
    """The portfolio in memory."""

    def __init__(self, clock: SimulatedClock, cash: D) -> None:
        self.clock = clock
        self.done: dict[str, Transaction] = {}
        self.lines: list[Saved] = []
        self.saved: list[SavedValue] = []
        self.marks: dict[UUID, D] = {}
        self.fail: Exception | None = None
        self._add(ledger.deposit(cash, Details(clock.now(), "start", "t")))

    def _add(self, change: Transaction) -> Saved:
        if change.details.reference not in self.done:
            self.done[change.details.reference] = change
            self.lines.append(Saved(uuid4(), ACCOUNT, len(self.done), self.clock.now(), change))
        reference = change.details.reference
        return next(line for line in self.lines if line.change.details.reference == reference)

    async def history(self, account_id: UUID, *, newest: int | None = None) -> list[Saved]:
        return self.lines[-newest:] if newest else list(self.lines)

    async def account(self, account_id: UUID) -> Account:
        return Account(account_id, "Test", Mode.PAPER, NOW)

    async def lots(self, account_id: UUID = ACCOUNT) -> dict[Holder, Lot]:
        return self.held()

    def held(self) -> dict[Holder, Lot]:
        return ledger.after({}, self.done.values())

    async def value(self, account_id: UUID) -> AccountValue:
        totals = {book: D(0) for book in Book}
        for entry in (entry for change in self.done.values() for entry in change.entries):
            totals[entry.book] += entry.amount
        now = self.clock.now()
        marks = {item: Mark(price, now) for item, price in self.marks.items()}
        missing = sum(1 for c in self.done.values() if c.kind is Kind.FILL and not c.fees_known)
        return valued(account_id, now, self.held(), totals, ITEMS, marks, missing)

    async def values(self, account_id: UUID) -> Sequence[SavedValue]:
        return self.saved

    async def record_fill(self, account_id: UUID, fill: Fill, details: Details) -> Saved:
        if self.fail is not None:
            raise self.fail
        reference = f"fill/{fill.broker_fill_id}"
        found = self.done.get(reference)
        if found is not None:
            if found.price != fill.price:
                raise LedgerMismatchError("other numbers")
            return self._add(found)
        full = Details(
            fill.filled_at, reference, details.trace_id, details.strategy_version_id,
            details.entry_id, details.purpose, fill.client_order_id,
        )  # fmt: skip
        return self._add(ledger.fill(ITEMS[fill.instrument_id], fill, self.held(), full))

    async def record_shared_fill(self, account_id: UUID, fill: Fill, details: Details) -> None:
        reference = f"fill/{fill.broker_fill_id}"
        if reference not in self.done:
            full = replace(details, reference=reference, order_id=fill.client_order_id)
            for change in ledger.shared_fill(ITEMS[fill.instrument_id], fill, self.held(), full):
                self._add(change)


class Decisions:
    """The saved risk decisions, in memory."""

    def __init__(self) -> None:
        self.decisions: dict[UUID, Decision] = {}

    @asynccontextmanager
    async def turn(self, account_id: UUID) -> AsyncIterator["Decisions"]:
        yield self

    async def approvals(self, now: datetime) -> list[WorkingOrder]:
        return [
            WorkingOrder(
                d.intent.intent_id, d.intent.strategy_version_id, scaled(d.intent, d.units).legs,
                d.intent.limit_price, sent=False,
            )
            for d in self.decisions.values()
            if d.units and d.expires_at > now
        ]  # fmt: skip

    async def save(self, decision: Decision) -> None:
        self.decisions[decision.id] = decision

    async def get(self, decision_id: UUID) -> Decision | None:
        return self.decisions.get(decision_id)

    async def newest(self, account_id: UUID | None, limit: int) -> list[Decision]:
        return list(self.decisions.values())[-limit:]


class Market:
    """Prices as risk sees them."""

    def __init__(self, clock: SimulatedClock) -> None:
        self.clock = clock
        self.prices = {ACME.id: "100", OTHER.id: "50"}
        self.priced_at: datetime | None = None
        """None means that every price is fresh."""
        self.volumes: list[Span] = []

    async def facts(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Facts]:
        now = self.priced_at or self.clock.now()
        return {
            item: facts(ITEMS[item], self.prices[item], known_at=now)
            for item in instrument_ids
            if item in self.prices
        }

    async def daily_volatility(self, instrument_id: UUID, as_of: datetime) -> D | None:
        return D("0.02")

    async def usual_volume(self, instrument_id: UUID, as_of: datetime) -> Sequence[Span]:
        return self.volumes

    async def fees_per_unit(self, intent: OrderIntent, as_of: datetime) -> D | None:
        return D(0)


class NoLimitsToday:
    def __init__(self) -> None:
        self.reasons: tuple[str, ...] = ()
        self.stopped = ""

    async def stops(self, account_id: UUID) -> str:
        return self.stopped

    async def blocks(self, account_id: UUID) -> tuple[str, ...]:
        return self.reasons

    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]:
        return []


class Desk:
    """Everything together. `restart` keeps what is saved and forgets the rest."""

    def __init__(self, *, cash: int = 120_000, ask_owner: bool = False) -> None:
        self.clock = SimulatedClock(NOW)
        self.books = Ledger(self.clock, D(cash))
        self.decisions, self.store = Decisions(), OrdersInMemory()
        self.market, self.safety = Market(self.clock), NoLimitsToday()
        self.broker = SimulatedBroker(ACCOUNT, self.clock, Names(), InMemory(D(cash)))
        self.ask_owner = ask_owner
        self.waited: list[float] = []
        self.seen = 0
        self.connect_error: Exception | None = None
        self.restart()

    def restart(self) -> None:
        self.risk = RiskService(RiskEngine(*limits()), self.decisions, self.safety, self.clock)
        self.orders = OrderService(
            OrderParts(
                self.store, self, self.risk, self.books, self.market, self.safety, self.clock,
                ask_owner=lambda _: self.ask_owner, sleep=self.sleep,
            )
        )  # fmt: skip

    async def sleep(self, seconds: float) -> None:
        self.waited.append(seconds)

    async def of(self, account_id: UUID) -> BrokerPort:
        if self.connect_error is not None:
            raise self.connect_error
        return self.broker

    async def ready(self) -> "Desk":
        cash = (await self.books.value(ACCOUNT)).cash
        self.books.saved = [SavedValue(ACCOUNT, self.clock.now(), cash, cash, cash)]
        assert (await self.check()).is_clean
        return self

    async def check(self) -> Check:
        return await self.orders.reconcile(ACCOUNT)

    async def price(self, item: Instrument, middle: str, size: int = 10_000) -> None:
        self.market.prices[item.id] = middle
        self.books.marks[item.id] = D(middle)
        now, cent, many = self.clock.now(), D("0.01"), D(size)
        await self.broker.on_quote(Quote(item.id, D(middle) - cent, D(middle) + cent, many, many, now, now))

    async def messages(self) -> list[BrokerUpdate]:
        """New ones, not handled yet."""
        self.seen, found = await self.broker.waiting(ACCOUNT, self.seen)
        return found

    async def hear(self) -> None:
        for update in await self.messages():
            await self.orders.handle(ACCOUNT, update)

    def held(self) -> dict[UUID, D]:
        return {holder.instrument_id: lot.quantity for holder, lot in self.books.held().items()}

    async def at_broker(self) -> int:
        """Every order that ever arrived there."""
        async with self.broker._storage.change() as books:
            return len(books.open) + len(books.ended)

    async def buy(self, quantity: int = 10, limit: str = "100.50") -> SavedOrder:
        return await self.orders.place(intent(quantity, limit))


def intent(
    quantity: int, limit: str | None = "100.50", item: Instrument = ACME, **changes: object
) -> OrderIntent:
    side = Side.BUY if quantity > 0 else Side.SELL
    purpose = changes.pop("purpose", Purpose.ENTRY)
    opens = purpose in {Purpose.ENTRY, Purpose.ADJUSTMENT}
    values: dict[str, object] = {
        "intent_id": uuid4(), "account_id": ACCOUNT, "strategy_version_id": STRATEGY, "mode": Mode.PAPER,
        "legs": (Leg(item.id, side, D(abs(quantity)), opens),),
        "limit_price": None if limit is None else D(limit), "purpose": purpose, "created_at": NOW,
        "trace_id": "trace",
    }  # fmt: skip
    return OrderIntent(**(values | changes))  # type: ignore[arg-type]


MINUTE = timedelta(minutes=1)
