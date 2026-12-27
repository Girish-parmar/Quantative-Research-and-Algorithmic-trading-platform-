"""Records every change of an account exactly once, and values what is held."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Fill, Mode
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.instruments.models import Instrument
from quantdesk.instruments.models import Kind as InstrumentKind
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.portfolio import ledger
from quantdesk.portfolio.errors import LedgerMismatchError, PortfolioError
from quantdesk.portfolio.ledger import Lots
from quantdesk.portfolio.models import (
    ZERO,
    Account,
    AccountValue,
    Book,
    Details,
    Difference,
    Greeks,
    HeldValue,
    Holder,
    Kind,
    Lot,
    Mark,
    Proof,
    Saved,
    SavedValue,
    Transaction,
)
from quantdesk.portfolio.ports import MarkSource
from quantdesk.portfolio.repository import PortfolioRepository

_LOGGER = logging.getLogger(__name__)
_CURRENCY = "USD"


class PortfolioService:
    def __init__(
        self, database: Database, clock: Clock, instruments: InstrumentReader, marks: MarkSource
    ) -> None:
        self._database = database
        self._clock = clock
        self._instruments = instruments
        self._marks = marks

    # ---- accounts ----

    async def open_account(self, name: str, mode: Mode, *, by: UUID) -> Account:
        if mode is Mode.LIVE:
            raise PortfolioError("A live account cannot be added in this application.")
        account = Account(new_id(), name, mode, self._clock.now())
        try:
            async with self._database.transaction() as session:
                await PortfolioRepository(session).add_account(account, by)
        except IntegrityError:
            raise PortfolioError(f"There is already an account with the name {name}.") from None
        return account

    async def accounts(self) -> list[Account]:
        async with self._database.transaction() as session:
            return await PortfolioRepository(session).accounts()

    async def account(self, account_id: UUID) -> Account:
        async with self._database.transaction() as session:
            return await _account(PortfolioRepository(session), account_id)

    # ---- changes ----

    async def _record(
        self, account_id: UUID, details: Details, same: Iterable[object], build: Callable[[Lots], Transaction]
    ) -> Saved:
        try:
            return await self._save(account_id, details, same, build)
        except LedgerMismatchError:
            _LOGGER.exception("ledger.mismatch")  # the error log makes a critical alert of it
            raise

    async def _save(
        self, account_id: UUID, details: Details, same: Iterable[object], build: Callable[[Lots], Transaction]
    ) -> Saved:
        asked = "|".join(str(item) for item in same)
        (saved,) = await self._save_all(account_id, details, asked, lambda lots: [build(lots)])
        return saved

    async def _save_all(
        self, account_id: UUID, details: Details, asked: str, build: Callable[[Lots], Sequence[Transaction]]
    ) -> list[Saved]:
        """All or nothing. The first change has the reference of the details, and it is saved once."""
        now = self._clock.now()
        if details.at.utcoffset() is None or details.at > now:
            raise PortfolioError("A change needs a time with a time zone, and it cannot be in the future.")
        async with self._database.transaction() as session:
            repository = PortfolioRepository(session)
            await _account(repository, account_id)
            await repository.lock(account_id)
            found = await repository.find(account_id, details.reference)
            if found is not None:
                if found[1] != asked and details.recorded_by is not None:
                    raise PortfolioError("This reference was already used with other numbers.")
                if found[1] != asked:
                    raise LedgerMismatchError(
                        f"{details.reference} came again with other numbers. Nothing was saved."
                    )
                return [found[0]]
            old = await repository.lots(account_id)
            changes = build(old)
            if any(entry.currency != _CURRENCY for change in changes for entry in change.entries):
                raise PortfolioError("Only US dollars can be recorded yet.")
            saved = [await repository.add(account_id, change, asked, now) for change in changes]
            await repository.replace_lots(account_id, old, ledger.after(old, changes))
            return saved

    async def deposit(self, account_id: UUID, amount: Decimal, details: Details) -> Saved:
        return await self._record(
            account_id, details, (Kind.DEPOSIT, amount), lambda _: ledger.deposit(amount, details)
        )

    async def record_fill(self, account_id: UUID, fill: Fill, details: Details) -> Saved:
        """The same fill of a broker is counted once, however often it arrives."""
        details = replace(details, at=fill.filled_at, reference=_of_fill(fill), order_id=fill.client_order_id)
        item = await self._instruments.get(fill.instrument_id, fill.filled_at)
        same = (Kind.FILL, item.id, fill.side, fill.quantity.normalize(), fill.price.normalize())
        saved = await self._record(
            account_id, details, same, lambda lots: ledger.fill(item, fill, lots, details)
        )
        if fill.fees is not None and not saved.change.fees_known:
            await self.record_fees(account_id, fill, details)
        return saved

    async def record_shared_fill(self, account_id: UUID, fill: Fill, details: Details) -> None:
        """An emergency closes what several strategies hold with one order. Each gets its part of the fill."""
        details = replace(details, at=fill.filled_at, reference=_of_fill(fill), order_id=fill.client_order_id)
        item = await self._instruments.get(fill.instrument_id, fill.filled_at)
        asked = "|".join(
            map(str, ("shared", item.id, fill.side, fill.quantity.normalize(), fill.price.normalize()))
        )
        try:
            (first, *_) = await self._save_all(
                account_id, details, asked, lambda lots: ledger.shared_fill(item, fill, lots, details)
            )
        except LedgerMismatchError:
            _LOGGER.exception("ledger.mismatch")
            raise
        if fill.fees is not None and not first.change.fees_known:
            strategy = first.change.details.strategy_version_id
            await self.record_fees(account_id, fill, replace(details, strategy_version_id=strategy))

    async def record_fees(self, account_id: UUID, fill: Fill, details: Details) -> Saved:
        """The broker told the fees of a fill later. Zero is also an answer."""
        if fill.fees is None:
            raise PortfolioError("These fees are not known yet.")
        fees, reference = fill.fees, f"fee/{_of_fill(fill)}"
        details = replace(details, at=fill.filled_at, reference=reference, order_id=fill.client_order_id)
        holder = Holder(fill.instrument_id, details.strategy_version_id)
        same = (Kind.FEE, fees.normalize())
        return await self._record(account_id, details, same, lambda _: ledger.fee(fees, details, holder))

    async def record_interest(self, account_id: UUID, amount: Decimal, details: Details) -> Saved:
        same = (Kind.INTEREST, amount)
        return await self._record(account_id, details, same, lambda _: ledger.interest(amount, details))

    async def record_dividend(
        self, account_id: UUID, instrument_id: UUID, for_one: Decimal, details: Details
    ) -> Saved:
        item = await self._instruments.get(instrument_id, details.at)
        same = (Kind.DIVIDEND, item.id, for_one)
        return await self._record(
            account_id, details, same, lambda lots: ledger.dividend(item, for_one, lots, details)
        )

    async def record_split(
        self, account_id: UUID, old_id: UUID, new_id: UUID, ratio: Decimal, details: Details
    ) -> Saved:
        """For a share both IDs are the same. An option becomes the new contract of the exchange."""
        new = await self._instruments.get(new_id, details.at)
        old = new if old_id == new_id else await self._instruments.get(old_id, new.valid_from)
        if old is not new and new.replaces_id != old.id:
            raise PortfolioError("The new contract does not replace the old one.")
        same = (Kind.SPLIT, old_id, new_id, ratio)
        return await self._record(
            account_id, details, same, lambda lots: ledger.split(old, new, ratio, lots, details)
        )

    async def record_cash_for_fraction(
        self, account_id: UUID, instrument_id: UUID, quantity: Decimal, amount: Decimal, details: Details
    ) -> Saved:
        item = await self._instruments.get(instrument_id, details.at)
        return await self._record(
            account_id,
            details,
            (Kind.CASH_FOR_FRACTION, item.id, quantity, amount),
            lambda lots: ledger.cash_for_fraction(item, quantity, amount, lots, details),
        )

    async def settle_option(
        self, account_id: UUID, kind: Kind, option_id: UUID, contracts: Decimal, details: Details
    ) -> Saved:
        """An assignment, an exercise, or an end without value."""
        if kind not in {Kind.ASSIGNMENT, Kind.EXERCISE, Kind.EXPIRY}:
            raise PortfolioError("An option ends by assignment, exercise or expiry.")
        option = await self._instruments.get(option_id, details.at)
        if option.kind is not InstrumentKind.OPTION or option.underlying_id is None:
            raise PortfolioError(f"{option.symbol} is not an option.")
        share = await self._instruments.get(option.underlying_id, details.at)
        return await self._record(
            account_id,
            details,
            (kind, option_id, contracts),
            lambda lots: ledger.settle_option(kind, option, share, contracts, lots, details),
        )

    async def correct(
        self,
        account_id: UUID,
        details: Details,
        *,
        instrument_id: UUID | None = None,
        quantity: Decimal = ZERO,
        amount: Decimal = ZERO,
    ) -> Saved:
        """The broker is right about what it holds. A correction stays visible as its own line."""
        item = await self._instruments.get(instrument_id, details.at) if instrument_id else None
        return await self._record(
            account_id,
            details,
            (Kind.CORRECTION, instrument_id, quantity, amount),
            lambda lots: ledger.correction(item, quantity, amount, lots, details),
        )

    # ---- reading ----

    async def lots(self, account_id: UUID) -> dict[Holder, Lot]:
        async with self._database.transaction() as session:
            return await PortfolioRepository(session).lots(account_id)

    async def history(self, account_id: UUID, *, newest: int | None = None) -> list[Saved]:
        async with self._database.transaction() as session:
            repository = PortfolioRepository(session)
            await _account(repository, account_id)
            return await repository.history(account_id, newest=newest)

    async def check(self, account_id: UUID, *, repair: bool = False) -> list[Difference]:
        """Work out every position again from the ledger. With `repair` the copy is replaced."""
        return list((await self.proof(account_id, repair=repair)).differences)

    async def proof(self, account_id: UUID, *, repair: bool = False) -> Proof:
        """Adds up every line one by one, so that the sums of the screen can be compared with them."""
        async with self._database.transaction() as session:
            repository = PortfolioRepository(session)
            await _account(repository, account_id)
            await repository.lock(account_id)
            saved = await repository.lots(account_id)
            changes = [item.change for item in await repository.history(account_id)]
            right = ledger.after({}, changes)
            if repair:
                await repository.replace_lots(account_id, saved, right)
        found = [
            Difference(holder, saved.get(holder, Lot()), right.get(holder, Lot()))
            for holder in sorted(saved.keys() | right.keys(), key=str)
            if saved.get(holder) != right.get(holder)
        ]
        if found:
            problem = LedgerMismatchError(f"{len(found)} saved positions do not agree with the ledger.")
            _LOGGER.error("ledger.positions_differ", exc_info=problem)
        books = dict.fromkeys(Book, ZERO)
        for change in changes:
            for entry in change.entries:
                books[entry.book] += entry.amount
        return Proof(len(changes), books, tuple(found))

    async def value(self, account_id: UUID) -> AccountValue:
        now = self._clock.now()
        async with self._database.transaction() as session:
            repository = PortfolioRepository(session)
            await _account(repository, account_id)
            await repository.lock(account_id)  # the positions and the sums belong to the same moment
            lots, totals = await repository.lots(account_id), await repository.totals(account_id)
            missing = await repository.fills_without_fees(account_id)
        ids = {holder.instrument_id for holder in lots}
        found = await asyncio.gather(*(self._instruments.get(item, now) for item in ids))
        marks = await self._marks.marks(ids, now) if ids else {}
        return valued(account_id, now, lots, totals, {item.id: item for item in found}, marks, missing)

    async def save_value(self, account_id: UUID, at: datetime | None = None) -> SavedValue:
        """For the history of returns. An account with an unknown price is not saved.

        `at` is the close of the day that this value belongs to.
        """
        value = await self.value(account_id)
        if value.equity is None:
            raise PortfolioError("A price is missing, so the value of the account is not known.")
        saved = SavedValue(account_id, at or value.as_of, value.equity, value.cash, value.deposits)
        async with self._database.transaction() as session:
            await PortfolioRepository(session).add_value(saved)
        return saved

    async def values(self, account_id: UUID) -> list[SavedValue]:
        async with self._database.transaction() as session:
            return await PortfolioRepository(session).values(account_id)


def _of_fill(fill: Fill) -> str:
    return f"fill/{fill.broker_fill_id}"


async def _account(repository: PortfolioRepository, account_id: UUID) -> Account:
    account = await repository.account(account_id)
    if account is None:
        raise PortfolioError("There is no such account.", code=ErrorCode.INPUT_NOT_FOUND)
    return account


def _sum(values: Iterable[Decimal | None]) -> Decimal | None:
    """One unknown part makes the sum unknown."""
    total = ZERO
    for value in values:
        if value is None:
            return None
        total += value
    return total


def valued(
    account_id: UUID,
    as_of: datetime,
    lots: Lots,
    totals: Mapping[Book, Decimal],
    items: Mapping[UUID, Instrument],
    marks: Mapping[UUID, Mark],
    fills_without_fees: int = 0,
) -> AccountValue:
    held = tuple(
        sorted(
            (
                _held(holder, lot, items[holder.instrument_id], marks.get(holder.instrument_id))
                for holder, lot in lots.items()
            ),
            key=lambda item: (item.symbol, str(item.holder.strategy_version_id)),
        )
    )
    held_value = _sum(item.value for item in held)
    return AccountValue(
        account_id=account_id,
        as_of=as_of,
        cash=totals[Book.CASH],
        held=held,
        equity=None if held_value is None else totals[Book.CASH] + held_value,
        open_profit=_sum(item.open_profit for item in held),
        closed_profit=-totals[Book.TRADING_PROFIT],
        fees=totals[Book.FEES],
        dividends=-totals[Book.DIVIDENDS],
        interest=-totals[Book.INTEREST],
        corrections=-totals[Book.CORRECTIONS],
        deposits=-totals[Book.DEPOSITS],
        fills_without_fees=fills_without_fees,
        greeks=_greeks(lots, items, marks),
    )


def _held(holder: Holder, lot: Lot, item: Instrument, mark: Mark | None) -> HeldValue:
    price = mark.price if mark else None
    worth = None if price is None else lot.quantity * price * item.multiplier
    profit = None if worth is None else worth - lot.cost
    return HeldValue(
        holder=holder,
        symbol=item.symbol,
        quantity=lot.quantity,
        cost=lot.cost,
        average_price=lot.cost / (lot.quantity * item.multiplier),
        price=price,
        priced_at=mark.priced_at if mark else None,
        value=profit if item.kind is InstrumentKind.FUTURE else worth,
        open_profit=profit,
    )


def _greeks(lots: Lots, items: Mapping[UUID, Instrument], marks: Mapping[UUID, Mark]) -> dict[UUID, Greeks]:
    """A share and a future have a delta of one, and no other Greek."""
    parts: dict[UUID, list[tuple[Decimal | None, ...]]] = defaultdict(list)
    for holder, lot in lots.items():
        item, mark = items[holder.instrument_id], marks.get(holder.instrument_id)
        units = lot.quantity * item.multiplier
        if item.kind is not InstrumentKind.OPTION:
            values: tuple[Decimal | None, ...] = (Decimal(1), ZERO, ZERO, ZERO)
        elif mark is None:
            values = (None,) * 4
        else:
            values = (mark.delta, mark.gamma, mark.theta, mark.vega)
        parts[item.underlying_id or item.id].append(
            tuple(None if value is None else value * units for value in values)
        )
    return {
        underlying: Greeks(*(_sum(column) for column in zip(*rows, strict=True)))
        for underlying, rows in parts.items()
    }


class BooksInMemory:
    """The ledger of one account in a backtest. The arithmetic is the same as for a paper account."""

    def __init__(
        self,
        account: Account,
        clock: Clock,
        items: Mapping[UUID, Instrument],
        marks: Callable[[], Mapping[UUID, Mark]],
    ) -> None:
        self._account = account
        self._clock = clock
        self._items = items
        self._marks = marks
        self._lines: list[Saved] = []
        self._by_reference: dict[str, Saved] = {}
        self._totals = dict.fromkeys(Book, ZERO)
        self._lots: dict[Holder, Lot] = {}
        self._values: list[SavedValue] = []

    def add(self, change: Transaction) -> Saved:
        known = self._by_reference.get(change.details.reference)
        if known is not None:
            return known
        saved = Saved(new_id(), self._account.id, len(self._lines) + 1, self._clock.now(), change)
        self._lines.append(saved)
        self._by_reference[change.details.reference] = saved
        self._lots = ledger.after(self._lots, [change])
        for entry in change.entries:
            self._totals[entry.book] += entry.amount
        return saved

    async def account(self, account_id: UUID) -> Account:
        return self._account

    async def lots(self, account_id: UUID) -> dict[Holder, Lot]:
        return dict(self._lots)

    async def history(self, account_id: UUID, *, newest: int | None = None) -> list[Saved]:
        return self._lines[-newest:] if newest else list(self._lines)

    async def value(self, account_id: UUID) -> AccountValue:
        now = self._clock.now()
        missing = sum(not line.change.fees_known for line in self._lines)
        return valued(account_id, now, self._lots, self._totals, self._items, self._marks(), missing)

    async def values(self, account_id: UUID) -> Sequence[SavedValue]:
        return self._values

    async def save_value(self) -> None:
        value = await self.value(self._account.id)
        if value.equity is None:
            raise PortfolioError("The account cannot be valued, because a price is missing.")
        self._values.append(
            SavedValue(self._account.id, value.as_of, value.equity, value.cash, value.deposits)
        )

    async def record_fill(self, account_id: UUID, fill: Fill, details: Details) -> Saved:
        details = replace(details, at=fill.filled_at, reference=_of_fill(fill), order_id=fill.client_order_id)
        return self.add(ledger.fill(self._items[fill.instrument_id], fill, self._lots, details))

    async def record_shared_fill(self, account_id: UUID, fill: Fill, details: Details) -> None:
        """Only the watchdog makes such fills, and there is none in a backtest."""
        raise PortfolioError("A backtest has no emergency.")
