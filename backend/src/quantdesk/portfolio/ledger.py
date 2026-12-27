"""Turns every event into entries that add up to zero. Pure arithmetic, without a database.

The cost of a position is its average cost. Selling a part takes the same part of the cost with it, and
closing everything takes all that is left, so nothing small stays behind.
"""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal

from quantdesk.core.domain import Fill, Side
from quantdesk.instruments.models import Instrument, Right
from quantdesk.instruments.models import Kind as InstrumentKind
from quantdesk.portfolio.errors import PortfolioError
from quantdesk.portfolio.models import (
    ZERO,
    Book,
    Details,
    Entry,
    Holder,
    Kind,
    Lot,
    Transaction,
    exact,
)

type Lots = Mapping[Holder, Lot]


def after(lots: Lots, transactions: Iterable[Transaction]) -> dict[Holder, Lot]:
    """The positions after these changes. From the beginning, this rebuilds every position."""
    found = dict(lots)
    for transaction in transactions:
        for entry in transaction.entries:
            if entry.book is Book.HOLDINGS and entry.holder is not None:
                old = found.get(entry.holder, Lot())
                new = Lot(old.quantity + entry.quantity, old.cost + entry.amount)
                found[entry.holder] = new
                if not new.quantity:
                    del found[entry.holder]
    return found


def _need_above_zero(value: Decimal, name: str) -> None:
    if not value.is_finite() or value <= 0:
        raise PortfolioError(f"The {name} must be above zero.")


def _trade(item: Instrument, holder: Holder, lot: Lot, change: Decimal, value: Decimal) -> list[Entry]:
    """`change` is bought (above zero) or sold, for `value` in total. The order: first close, then open."""
    closing = ZERO
    if lot.quantity * change < 0:
        closing = min(abs(change), abs(lot.quantity)).copy_sign(change)
    opening = change - closing
    closing_value = value if not opening else exact(value * closing / change)
    paid = closing_value.copy_sign(change)
    left = lot.quantity + closing
    cost = -lot.cost if not left else exact(lot.cost * closing / lot.quantity)
    is_future = item.kind is InstrumentKind.FUTURE
    entries = []
    if closing:
        profit = cost - paid  # both are below zero for a sale: what it had cost, and what came in
        entries.append(Entry(Book.HOLDINGS, cost, item.currency, holder, closing))
        entries.append(Entry(Book.TRADING_PROFIT, -profit, item.currency, holder))
        if is_future:
            entries.append(Entry(Book.FUTURES_VALUE, -cost, item.currency, holder))
            entries.append(Entry(Book.CASH, profit, item.currency))
        else:
            entries.append(Entry(Book.CASH, -paid, item.currency))
    if opening:
        spent = (value - closing_value).copy_sign(opening)
        other = Book.FUTURES_VALUE if is_future else Book.CASH
        entries.append(Entry(Book.HOLDINGS, spent, item.currency, holder, opening))
        entries.append(Entry(other, -spent, item.currency, holder if is_future else None))
    return entries


def _paid(amount: Decimal, book: Book, holder: Holder | None, currency: str = "USD") -> list[Entry]:
    """Money that leaves the account. An amount below zero comes in."""
    amount = exact(amount)
    return [Entry(book, amount, currency, holder), Entry(Book.CASH, -amount, currency)]


def deposit(amount: Decimal, details: Details) -> Transaction:
    """An amount below zero is a withdrawal."""
    if not amount.is_finite() or not amount:
        raise PortfolioError("The amount cannot be zero.")
    return Transaction(Kind.DEPOSIT, details, tuple(_paid(-amount, Book.DEPOSITS, None)))


def fill(item: Instrument, done: Fill, lots: Lots, details: Details) -> Transaction:
    if done.instrument_id != item.id:
        raise PortfolioError("The fill belongs to another instrument.")
    holder = Holder(item.id, details.strategy_version_id)
    change = done.quantity if done.side is Side.BUY else -done.quantity
    value = exact(done.quantity * done.price * item.multiplier)
    if value < 0:
        raise PortfolioError("A price below zero cannot be recorded yet.")
    entries = _trade(item, holder, lots.get(holder, Lot()), change, value)
    if done.fees:
        entries += _paid(done.fees, Book.FEES, holder, item.currency)
    return Transaction(
        Kind.FILL, details, tuple(entries), item.id, change, done.price, fees_known=done.fees is not None
    )


def shared_fill(item: Instrument, done: Fill, lots: Lots, details: Details) -> list[Transaction]:
    """One fill that closes what several strategies hold, one after the other. The fees go with the first."""
    left = done.quantity
    found: list[Transaction] = []
    wanted = 1 if done.side is Side.SELL else -1
    held = sorted(lots.items(), key=lambda pair: str(pair[0].strategy_version_id))
    parts = [
        (holder.strategy_version_id, abs(lot.quantity))
        for holder, lot in held
        if holder.instrument_id == item.id and lot.quantity * wanted > 0
    ]
    for strategy, size in [*parts, (None, left)]:  # what nobody held belongs to no strategy
        quantity = min(left, size)
        if not quantity:
            continue
        left -= quantity
        number = len(found) + 1
        fees = done.fees if number == 1 else ZERO
        reference = details.reference if number == 1 else f"{details.reference}/{number}"
        own = replace(details, reference=reference, strategy_version_id=strategy)
        change = fill(item, replace(done, quantity=quantity, fees=fees), lots, own)
        lots = after(lots, [change])
        found.append(change)
    return found


def fee(amount: Decimal, details: Details, holder: Holder | None = None) -> Transaction:
    """A fee that is known later than its fill, or that belongs to the whole account."""
    return Transaction(
        Kind.FEE, details, tuple(_paid(amount, Book.FEES, holder)), holder.instrument_id if holder else None
    )


def interest(amount: Decimal, details: Details) -> Transaction:
    """Received is above zero, paid is below."""
    return Transaction(Kind.INTEREST, details, tuple(_paid(-amount, Book.INTEREST, None)))


def dividend(item: Instrument, for_one: Decimal, lots: Lots, details: Details) -> Transaction:
    """Whoever is short pays it."""
    _need_above_zero(for_one, "dividend")
    entries: list[Entry] = []
    for holder, lot in _of(item, lots):
        entries += _paid(-lot.quantity * for_one * item.multiplier, Book.DIVIDENDS, holder, item.currency)
    return Transaction(Kind.DIVIDEND, details, tuple(entries), item.id, None, for_one)


def _of(item: Instrument, lots: Lots) -> list[tuple[Holder, Lot]]:
    found = [(holder, lot) for holder, lot in lots.items() if holder.instrument_id == item.id]
    if not found:
        raise PortfolioError(f"{item.symbol} is not held.")
    return sorted(found, key=lambda pair: str(pair[0].strategy_version_id))


def split(old: Instrument, new: Instrument, ratio: Decimal, lots: Lots, details: Details) -> Transaction:
    """2 for 1 has the ratio 2. The cost stays the same. An option becomes another contract."""
    _need_above_zero(ratio, "ratio")
    entries = []
    for holder, lot in _of(old, lots):
        target = replace(holder, instrument_id=new.id)
        entries.append(Entry(Book.HOLDINGS, -lot.cost, old.currency, holder, -lot.quantity))
        entries.append(Entry(Book.HOLDINGS, lot.cost, new.currency, target, exact(lot.quantity * ratio)))
    return Transaction(Kind.SPLIT, details, tuple(entries), new.id, None, ratio)


def cash_for_fraction(
    item: Instrument, quantity: Decimal, amount: Decimal, lots: Lots, details: Details
) -> Transaction:
    """After a split the broker pays money for a part of a share."""
    _need_above_zero(quantity, "quantity")
    holder = Holder(item.id, details.strategy_version_id)
    lot = lots.get(holder, Lot())
    if quantity >= 1 or quantity > abs(lot.quantity):
        raise PortfolioError("Only a part of one held share can be paid out.")
    change = -quantity.copy_sign(lot.quantity)
    entries = _trade(item, holder, lot, change, exact(amount))
    return Transaction(Kind.CASH_FOR_FRACTION, details, tuple(entries), item.id, change)


def settle_option(
    kind: Kind, option: Instrument, share: Instrument, contracts: Decimal, lots: Lots, details: Details
) -> Transaction:
    """The option leaves at zero. With an exercise or assignment, shares move at the strike price.

    So the premium is profit or loss of the option, and the shares cost the strike. The sum is right, but a
    tax report may divide it in another way.
    """
    _need_above_zero(contracts, "number of contracts")
    if option.underlying_id != share.id or option.strike is None or option.right is None:
        raise PortfolioError("The option and the share do not belong together.")
    if option.adjusted and kind is not Kind.EXPIRY:
        raise PortfolioError("A changed contract delivers something unusual. Record it as a correction.")
    is_short = kind is Kind.ASSIGNMENT
    found = [pair for pair in _of(option, lots) if kind is Kind.EXPIRY or (pair[1].quantity < 0) == is_short]
    if sum((abs(lot.quantity) for _, lot in found), ZERO) < contracts:
        raise PortfolioError("Fewer contracts are held on that side.")
    entries: list[Entry] = []
    current, left = dict(lots), contracts
    for holder, lot in found:
        part = min(left, abs(lot.quantity))
        if not part:
            break
        left -= part
        entries += _trade(option, holder, lot, -part.copy_sign(lot.quantity), ZERO)
        if kind is Kind.EXPIRY:
            continue
        target = replace(holder, instrument_id=share.id)
        shares = part * option.multiplier
        # A sold put buys shares and a sold call delivers them. For the buyer it is the other way round.
        buys = (option.right is Right.PUT) == is_short
        value = exact(shares * option.strike * share.multiplier)
        entries += _trade(share, target, current.get(target, Lot()), shares if buys else -shares, value)
    return Transaction(kind, details, tuple(entries), option.id, contracts, option.strike)


def correction(
    item: Instrument | None, quantity: Decimal, amount: Decimal, lots: Lots, details: Details
) -> Transaction:
    """Makes the ledger agree with the broker. `quantity` and `amount` are what has to be added."""
    if details.recorded_by is None or not details.reason.strip():
        raise PortfolioError("A correction needs a person and a reason.")
    entries: list[Entry] = []
    if amount:
        entries += _paid(-amount, Book.CORRECTIONS, None)
    if item is not None and quantity:
        holder = Holder(item.id, details.strategy_version_id)
        lot = lots.get(holder, Lot())
        # What appears has the average cost of what is held, or none if nothing is known.
        cost = exact(lot.cost * quantity / lot.quantity) if lot.quantity else ZERO
        if not lot.quantity + quantity:
            cost = -lot.cost
        entries.append(Entry(Book.HOLDINGS, cost, item.currency, holder, quantity))
        entries.append(Entry(Book.CORRECTIONS, -cost, item.currency, holder))
    if not entries:
        raise PortfolioError("There is nothing to correct.")
    return Transaction(Kind.CORRECTION, details, tuple(entries), item.id if item else None, quantity)
