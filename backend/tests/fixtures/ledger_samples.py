"""An account whose changes are made one after the other, without a database."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from itertools import count
from typing import Any
from uuid import UUID, uuid4

from quantdesk.core.domain import Fill, Side
from quantdesk.instruments.models import Instrument, OptionName, Right
from quantdesk.instruments.models import Kind as InstrumentKind
from quantdesk.portfolio import ledger
from quantdesk.portfolio.models import Book, Details, Holder, Lot, Saved, Transaction

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
EXPIRY = date(2026, 3, 20)
_NUMBERS = count()


def share(symbol: str = "ACME") -> Instrument:
    return Instrument(uuid4(), InstrumentKind.SHARE, symbol, "NYSE", "USD", D(1), D("0.01"), START)


def option(right: Right, strike: int, under: Instrument, **changes: Any) -> Instrument:
    name = OptionName("ACME", EXPIRY, right, D(strike))
    values: dict[str, Any] = {
        "id": uuid4(), "kind": InstrumentKind.OPTION, "symbol": name.compact, "exchange": "OPRA",
        "currency": "USD", "multiplier": D(100), "tick_size": D("0.01"), "valid_from": START,
        "underlying_id": under.id, "expiry": EXPIRY, "strike": D(strike), "right": right,
    }  # fmt: skip
    return Instrument(**(values | changes))


ACME = share()
FUTURE = Instrument(
    uuid4(), InstrumentKind.FUTURE, "/ESH6", "CME", "USD", D(50), D("0.25"), START, expiry=EXPIRY
)
PUT, CALL = option(Right.PUT, 50, ACME), option(Right.CALL, 50, ACME)


def details(strategy: UUID | None = None, **changes: Any) -> Details:
    values: dict[str, Any] = {"at": NOW, "reference": f"r{next(_NUMBERS)}", "trace_id": "t"} | changes
    return Details(strategy_version_id=strategy, **values)


class Account:
    """`minute` is the time of the next change, counted from NOW."""

    def __init__(self) -> None:
        self.history: list[Transaction] = []
        self.saved: list[Saved] = []
        self.lots: dict[Holder, Lot] = {}
        self.minute = 0
        self._id = uuid4()

    @property
    def now(self) -> datetime:
        return NOW + timedelta(minutes=self.minute)

    def add(self, transaction: Transaction) -> Transaction:
        self.history.append(transaction)
        self.saved.append(Saved(uuid4(), self._id, len(self.history), self.now, transaction))
        self.lots = ledger.after(self.lots, [transaction])
        return transaction

    def trade(
        self, item: Instrument, quantity: int | str, price: str, fees: str | None = "0",
        strategy: UUID | None = None, entry: UUID | None = None,
    ) -> Transaction:  # fmt: skip
        size = D(quantity)
        side = Side.BUY if size > 0 else Side.SELL
        known = None if fees is None else D(fees)
        done = Fill(uuid4().hex, "o", item.id, side, abs(size), D(price), known, self.now)
        found = details(strategy, at=self.now, entry_id=entry, reference=f"fill/{done.broker_fill_id}")
        return self.add(ledger.fill(item, done, self.lots, found))

    def total(self, book: Book) -> Any:
        return sum((item.total(book) for item in self.history), D(0))

    @property
    def cash(self) -> Any:
        return self.total(Book.CASH)

    @property
    def profit(self) -> Any:
        return -self.total(Book.TRADING_PROFIT)

    def lot(self, item: Instrument, strategy: UUID | None = None) -> Any:
        found = self.lots.get(Holder(item.id, strategy), Lot())
        return found.quantity, found.cost
