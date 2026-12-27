"""Accounts, entries of the ledger, and what follows from them."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from uuid import UUID

from quantdesk.core.domain import Mode
from quantdesk.portfolio.errors import LedgerMismatchError

ZERO = Decimal(0)
_SMALLEST = Decimal("0.0000000001")


def exact(amount: Decimal) -> Decimal:
    """Amounts have ten decimals. A number is rounded once and then used on both sides."""
    return amount.quantize(_SMALLEST, ROUND_HALF_EVEN)


class Book(StrEnum):
    """The places money can be in. What we own is above zero; what we earned or got is below zero."""

    CASH = "cash"
    HOLDINGS = "holdings"
    """Everything that is held, at its cost."""
    FUTURES_VALUE = "futures_value"
    """A future is not paid for when it is bought. This takes its cost out of the holdings again."""
    DEPOSITS = "deposits"
    TRADING_PROFIT = "trading_profit"
    FEES = "fees"
    DIVIDENDS = "dividends"
    INTEREST = "interest"
    CORRECTIONS = "corrections"


class Kind(StrEnum):
    DEPOSIT = "deposit"
    FILL = "fill"
    FEE = "fee"
    DIVIDEND = "dividend"
    INTEREST = "interest"
    SPLIT = "split"
    CASH_FOR_FRACTION = "cash_for_fraction"
    ASSIGNMENT = "assignment"
    EXERCISE = "exercise"
    EXPIRY = "expiry"
    CORRECTION = "correction"


@dataclass(frozen=True, slots=True)
class Account:
    id: UUID
    name: str
    mode: Mode
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Holder:
    """A strategy version holds its own part of an account. None is what no strategy bought."""

    instrument_id: UUID
    strategy_version_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Lot:
    """Quantity and cost. Both are below zero for a short position."""

    quantity: Decimal = ZERO
    cost: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class Entry:
    book: Book
    amount: Decimal
    currency: str = "USD"
    holder: Holder | None = None
    quantity: Decimal = ZERO
    """Only for holdings: the change of the quantity."""


@dataclass(frozen=True, slots=True)
class Details:
    """Where a change came from."""

    at: datetime
    reference: str
    """Unique within an account, such as the fill ID of the broker. The same one is never counted twice."""
    trace_id: str
    strategy_version_id: UUID | None = None
    entry_id: UUID | None = None
    """The step that opened the position (T052). It joins the fills of one trade."""
    purpose: str = ""
    order_id: str = ""
    reason: str = ""
    recorded_by: UUID | None = None


@dataclass(frozen=True, slots=True)
class Transaction:
    kind: Kind
    details: Details
    entries: tuple[Entry, ...]
    instrument_id: UUID | None = None
    quantity: Decimal | None = None
    """Bought is above zero, sold is below."""
    price: Decimal | None = None
    fees_known: bool = True

    def __post_init__(self) -> None:
        if not self.entries:
            raise LedgerMismatchError("A change of the ledger has no entries.")
        totals: dict[str, Decimal] = defaultdict(Decimal)
        for entry in self.entries:
            if not entry.amount.is_finite() or not entry.quantity.is_finite():
                raise LedgerMismatchError("An amount in the ledger is not a number.")
            if entry.book is Book.HOLDINGS and entry.holder is None:
                raise LedgerMismatchError("A holding in the ledger has no instrument.")
            totals[entry.currency] += entry.amount
        if any(totals.values()):
            raise LedgerMismatchError("The two sides of a change in the ledger are not equal.")

    def total(self, book: Book) -> Decimal:
        return sum((entry.amount for entry in self.entries if entry.book is book), ZERO)


@dataclass(frozen=True, slots=True)
class Saved:
    """A change as it is in the ledger."""

    id: UUID
    account_id: UUID
    number: int
    """Counts up without a gap, for each account."""
    recorded_at: datetime
    change: Transaction


@dataclass(frozen=True, slots=True)
class Difference:
    """A saved position that does not agree with the ledger."""

    holder: Holder
    saved: Lot
    ledger: Lot


@dataclass(frozen=True, slots=True)
class Mark:
    """The price of one unit now, and its Greeks if it is an option. None is not known."""

    price: Decimal | None
    priced_at: datetime | None = None
    delta: Decimal | None = None
    gamma: Decimal | None = None
    theta: Decimal | None = None
    vega: Decimal | None = None


@dataclass(frozen=True, slots=True)
class HeldValue:
    holder: Holder
    symbol: str
    quantity: Decimal
    cost: Decimal
    average_price: Decimal
    price: Decimal | None
    priced_at: datetime | None
    value: Decimal | None
    """For a future this is its profit, because nothing was paid for it."""
    open_profit: Decimal | None


@dataclass(frozen=True, slots=True)
class Greeks:
    """For one dollar of movement of each underlying. None if one of the options has no value for it."""

    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None


@dataclass(frozen=True, slots=True)
class AccountValue:
    account_id: UUID
    as_of: datetime
    cash: Decimal
    held: tuple[HeldValue, ...]
    equity: Decimal | None
    """None if one price is missing. A part of the account is never shown as the whole."""
    open_profit: Decimal | None
    closed_profit: Decimal
    fees: Decimal
    dividends: Decimal
    interest: Decimal
    corrections: Decimal
    deposits: Decimal
    fills_without_fees: int
    """Fills whose fees the broker did not report yet."""
    greeks: dict[UUID, Greeks]
    """By underlying."""


@dataclass(frozen=True, slots=True)
class Proof:
    """Every line of the ledger added up again, without the copies that make the screens fast."""

    lines: int
    books: dict[Book, Decimal]
    differences: tuple[Difference, ...]
    """Positions whose copy does not agree with the ledger."""


@dataclass(frozen=True, slots=True)
class SavedValue:
    """The account value at one moment, for the history of returns."""

    account_id: UUID
    at: datetime
    equity: Decimal
    cash: Decimal
    deposits: Decimal
