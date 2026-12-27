"""Everything that happens to an order. No way leads to a broker without a decision of risk."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from quantdesk.brokers.models import BrokerOrder, BrokerUpdate
from quantdesk.brokers.ports import BrokerPort, Brokers
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Fill, OrderIntent, OrderState, Purpose
from quantdesk.core.errors import AppError, ErrorCode, OrderError
from quantdesk.core.ids import is_emergency, new_trace_id
from quantdesk.core.retry import retry_read
from quantdesk.orders.errors import OrderStateError, RecordsDifferError
from quantdesk.orders.lifecycle import AT_BROKER, after, contradicts, move
from quantdesk.orders.models import Check, Finding, Message, OrderEvent, Part, Problem, SavedOrder, Seen
from quantdesk.orders.ports import Books, MarketFacts, OrderStore, Safety
from quantdesk.orders.reconcile import Ours, Theirs, compare
from quantdesk.orders.router import OrderRouter
from quantdesk.portfolio.models import AccountValue, Details
from quantdesk.risk.models import RiskSnapshot, WorkingOrder, units_of
from quantdesk.risk.ports import RiskGate

_LOGGER = logging.getLogger(__name__)
_NEW_YORK = ZoneInfo("America/New_York")
_ZERO = Decimal(0)
S = OrderState

_MISSING_FOR = timedelta(seconds=10)
"""The broker must say twice, at least this far apart, that it does not have an order (design)."""
_STILL_SENDING = timedelta(seconds=20)
"""Longer than the router waits for an answer. After it, the process that was sending has stopped."""
_CANCEL_AGAIN = timedelta(seconds=10)
_RESUME = timedelta(minutes=1)
"""After a restart an unsent order may go on for this long. Then it is too old (my choice)."""
_NOT_SENT = {S.CREATED, S.APPROVED, S.WAITING_FOR_OWNER}
OWNER_TIME = timedelta(minutes=5)
"""The time to approve an order. Prices move on (my choice)."""
CHECK_EVERY = timedelta(minutes=5)
_CHECK_TOO_OLD = timedelta(minutes=15)
"""Three missed comparisons (my choice)."""
_CHECK_AGAIN = timedelta(minutes=1)
_SETTLE_SECONDS = 2
_MORE_LOOKS = 2
_LONG_AGO = timedelta(days=7)
_FIRST_LOOK_BACK = timedelta(days=7)
_OVERLAP = timedelta(hours=1)
_READ_SECONDS = 20


def _midnight(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(_NEW_YORK), time(), _NEW_YORK)


def _whole(order: SavedOrder | None) -> Decimal:
    if order is None or order.part is None:
        return Decimal(1)
    return Decimal(order.part.units) / units_of(order.intent.legs)


class AccountSnapshot:
    """What risk looks at, read while the account is locked."""

    def __init__(
        self,
        store: OrderStore,
        books: Books,
        market: MarketFacts,
        safety: Safety,
        planned_loss: Decimal | None,
        order: SavedOrder | None = None,
    ) -> None:
        self._store = store
        self._books = books
        self._market = market
        self._safety = safety
        self._planned_loss = planned_loss
        self._order = order

    async def read(self, intent: OrderIntent, as_of: datetime) -> RiskSnapshot:
        order, account_id = self._order, intent.account_id
        found = await self.account(account_id, as_of, {leg.instrument_id for leg in intent.legs})
        entries = await self._store.entries_since(
            account_id, intent.strategy_version_id, _midnight(as_of), order.entry_id if order else None
        )
        return replace(
            found,
            entries_today=entries,
            fees_per_unit=await self._market.fees_per_unit(intent, as_of),
            planned_loss=self._planned_loss,
            whole=_whole(order),
        )

    async def account(
        self, account_id: UUID, as_of: datetime, also: Collection[UUID] = frozenset()
    ) -> RiskSnapshot:
        """The account as it is now, without a new order."""
        value = await self._books.value(account_id)
        working = [
            order
            for order in await self._store.open(account_id)
            if order.state is not S.CREATED and order.left
        ]
        positions = _positions(value)
        ids = {*also, *positions}
        ids |= {leg.instrument_id for order in working for leg in order.left}
        start, peak = await self._history(value, _midnight(as_of))
        return RiskSnapshot(
            account_id=account_id,
            as_of=as_of,
            equity=value.equity,
            cash=value.cash,
            day_start_equity=start,
            peak_equity=peak,
            positions=positions,
            working=tuple(
                WorkingOrder(
                    order.intent.intent_id,
                    order.intent.strategy_version_id,
                    order.left,
                    order.intent.limit_price,
                    sent=order.state in AT_BROKER,
                )
                for order in working
            ),
            facts=await self._market.facts(ids, as_of),
            orders_last_minute=await self._store.sent_since(account_id, as_of - timedelta(minutes=1)),
            entries_today=0,
            fees_per_unit=None,
            blocked=await self.blocked(account_id, as_of),
        )

    async def _history(
        self, value: AccountValue, midnight: datetime
    ) -> tuple[Decimal | None, Decimal | None]:
        """The value at the start of the day and the highest one, as if today's deposits were always there."""
        if value.equity is None:
            return None, None
        saved = [
            (item.at, item.equity - item.deposits + value.deposits)
            for item in await self._books.values(value.account_id)
        ]
        before = [equity for at, equity in saved if at < midnight]
        start = before[-1] if before else None
        if start is None and not saved and not value.held:
            start = value.deposits  # a new account
        elif start is None and saved:
            start = max(saved[0][1], value.deposits)  # its first day
        return start, max([value.equity, value.deposits, *(equity for _, equity in saved)])

    async def blocked(self, account_id: UUID, now: datetime) -> tuple[str, ...]:
        """Why nothing new may begin on this account now."""
        found = list(await self._safety.blocks(account_id))
        check = await self._store.last_check(account_id)
        if check is None:
            found.append("The records were not compared with the broker yet.")
        elif not check.is_clean:
            found.append("The records and the broker do not agree.")
        elif now - check.at > _CHECK_TOO_OLD:
            found.append("The last comparison with the broker is too old.")
        if await self._store.unsettled(account_id, now - _LONG_AGO):
            found.append("A trade is not in the ledger yet.")
        return tuple(found)


def _positions(value: AccountValue) -> dict[UUID, Decimal]:
    """Of all strategies together."""
    total: dict[UUID, Decimal] = {}
    for held in value.held:
        item = held.holder.instrument_id
        total[item] = total.get(item, _ZERO) + held.quantity
    return {item: quantity for item, quantity in total.items() if quantity}


@dataclass(frozen=True, slots=True)
class OrderParts:
    """Everything that orders work with."""

    store: OrderStore
    brokers: Brokers
    risk: RiskGate
    books: Books
    market: MarketFacts
    safety: Safety
    clock: Clock
    ask_owner: Callable[[OrderIntent], bool]
    """Whether a person has to approve this order first."""
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


class OrderService:
    def __init__(self, parts: OrderParts) -> None:
        self._parts = parts
        self._store = parts.store
        self._clock = parts.clock
        self._router = OrderRouter(parts.store, parts.brokers, parts.risk, parts.clock)

    # ---- sending ----

    async def place(
        self,
        intent: OrderIntent,
        *,
        entry_id: UUID | None = None,
        planned_loss: Decimal | None = None,
        seen: Seen | None = None,
        part: Part | None = None,
    ) -> SavedOrder:
        """The same intent is one order, however often it is placed. It goes on where it stopped."""
        now = self._clock.now()
        new = SavedOrder(
            intent, S.CREATED, now, now, entry_id=entry_id, planned_loss=planned_loss, seen=seen, part=part
        )
        if part is not None:
            await self._check_part(new, part)
        order = await self._store.add(new)
        if order.state not in {S.CREATED, S.APPROVED} or order.cancel_asked:
            return order
        return await self._decide(order)

    async def _check_part(self, order: SavedOrder, part: Part) -> None:
        """The last guard, whatever the method asks for: all parts together are never more than the whole."""
        account_id = order.intent.account_id
        others = [
            item for item in await self._store.of_entry(account_id, part.of)
            if item.id != order.id and item.intent.purpose == order.intent.purpose
        ]  # fmt: skip
        settling = await self.unsettled(account_id)
        if any(item.is_open or item.id in settling for item in others):
            raise OrderStateError("The part before this one has not ended yet.")
        if any(item.part is None or item.part.units != part.units for item in others):
            raise OrderStateError("This order belongs to another entry.")
        if order.entry_id != part.of or self._clock.now() >= part.ends_at:
            raise OrderStateError("This entry is over.")
        if sum(item.units_done for item in others) + units_of(order.intent.legs) > part.units:
            raise OrderStateError("All parts together would be more than the whole entry.")

    async def _decide(self, order: SavedOrder) -> SavedOrder:
        parts = self._parts
        await self.record_fills(order.intent.account_id)
        stopped = await parts.safety.stops(order.intent.account_id)
        if stopped:
            return await self._change(order.id, lambda now, _: self._refused(now, stopped))
        reader = self._reader(order)
        decision, approved = await parts.risk.decide(order.intent, reader)
        if approved is None:
            reason = " ".join(result.reason for result in decision.results if result.reason)
            return await self._change(order.id, lambda now, _: self._refused(now, reason))

        def accept(now: SavedOrder, _: object) -> SavedOrder:
            if now.state not in _NOT_SENT:
                return now
            if now.state is S.CREATED:
                now = move(now, S.APPROVED, self._clock.now())
            return replace(now, intent=approved.intent)

        order = await self._change(order.id, accept)
        if order.state not in _NOT_SENT:
            return order
        if order.approved_by is None and parts.ask_owner(order.intent):
            return await self._move(order.id, S.WAITING_FOR_OWNER)
        try:
            return await self._router.send(order, approved)
        except AppError as error:  # nothing was sent, or somebody else is sending it
            reason = error.message
            return await self._change(order.id, lambda now, _: self._refused(now, reason))

    def _reader(self, order: SavedOrder | None = None) -> AccountSnapshot:
        parts, planned = self._parts, order.planned_loss if order else None
        return AccountSnapshot(parts.store, parts.books, parts.market, parts.safety, planned, order)

    async def snapshot(self, account_id: UUID) -> RiskSnapshot:
        """What risk would see now, to show how much of each limit is used."""
        return await self._reader().account(account_id, self._clock.now())

    async def blocked(self, account_id: UUID) -> tuple[str, ...]:
        """Why no new position may begin now."""
        return await self._reader().blocked(account_id, self._clock.now())

    def _refused(self, order: SavedOrder, reason: str) -> SavedOrder:
        if order.state not in _NOT_SENT:  # another process was faster and has sent it
            return order
        moment = self._clock.now()
        if order.state is S.APPROVED:  # the table has no direct way
            order = move(order, S.WAITING_FOR_OWNER, moment)
        return move(order, S.RISK_REFUSED, moment, reason or "Risk did not allow this order.")

    async def approve(self, client_order_id: str, *, by: UUID) -> SavedOrder:
        """The owner agrees. At its next turn the trading process asks risk again, with fresh prices."""

        def agree(order: SavedOrder, _: object) -> SavedOrder:
            if order.state is not S.WAITING_FOR_OWNER or order.cancel_asked:
                raise OrderStateError("This order does not wait for an approval.")
            if self._clock.now() - order.updated_at > OWNER_TIME:
                raise OrderStateError("This order waited too long. A new one is needed.")
            return replace(order, approved_by=order.approved_by or by)

        await self.get(client_order_id)
        return await self._change(client_order_id, agree)

    async def decline(self, client_order_id: str) -> SavedOrder:
        order = await self.get(client_order_id)
        if order.state is not S.WAITING_FOR_OWNER:
            raise OrderStateError("This order does not wait for an approval.")
        return await self._move(order.id, S.DECLINED, "The owner declined it.")

    # ---- cancelling ----

    async def ask_cancel(self, client_order_id: str) -> SavedOrder:
        """Only notes the wish. The process that talks to the broker does it at its next turn."""

        def ask(order: SavedOrder, _: object) -> SavedOrder:
            if not order.is_open:
                raise OrderStateError("This order has ended already.")
            return replace(order, cancel_asked=True, updated_at=self._clock.now())

        return await self._change(client_order_id, ask)

    async def cancel(self, client_order_id: str) -> SavedOrder:
        order = await self.get(client_order_id)
        if not order.is_open:
            return order
        return await self._stop(await self.ask_cancel(client_order_id))

    async def _stop(self, order: SavedOrder) -> SavedOrder:
        if order.state in _NOT_SENT:
            return await self._change(order.id, lambda now, _: self._never_sent(now))
        if order.state not in AT_BROKER:
            return order
        if order.state in {S.ACCEPTED, S.PARTLY_FILLED}:
            order = await self._move(order.id, S.CANCEL_REQUESTED)
        broker = await self._parts.brokers.of(order.intent.account_id)

        async def once() -> None:
            found = await broker.find(order.id)
            if found is not None and found.is_open:
                await broker.cancel(order.id)

        told = self._clock.now()
        await self._change(order.id, lambda now, _: replace(now, cancel_told_at=told))
        await retry_read(once, timeout=_READ_SECONDS, sleep=self._parts.sleep)
        return await self._look_up(order, broker)

    def _never_sent(self, order: SavedOrder) -> SavedOrder:
        moment, reason = self._clock.now(), "It was stopped before it was sent."
        if order.state is S.CREATED:
            return move(order, S.RISK_REFUSED, moment, reason)
        if order.state is S.APPROVED:
            order = move(order, S.WAITING_FOR_OWNER, moment)
        return move(order, S.DECLINED, moment, reason) if order.state is S.WAITING_FOR_OWNER else order

    async def cancel_entries(self, account_id: UUID) -> None:
        """Exits stay: they protect."""
        for order in await self._store.open(account_id):
            if order.intent.purpose == Purpose.ENTRY and not order.cancel_asked:
                await self.ask_cancel(order.id)

    # ---- messages ----

    async def handle(self, account_id: UUID, update: BrokerUpdate) -> None:
        """One message. The same one twice, a late one or a strange order of messages does no harm."""
        news = update.order
        if is_emergency(news.client_order_id):
            await self._record_emergency(account_id, update.fill)
            return
        known = await self._store.get(news.client_order_id)
        if known is None or known.intent.account_id != account_id:
            _LOGGER.warning("order.not_ours")  # the comparison with the broker reports it
            return
        await self._apply(known, news, Message(update.event_id, self._clock.now(), news, update.fill))

    async def _apply(self, known: SavedOrder, news: BrokerOrder, message: Message | None) -> SavedOrder:
        account_id = known.intent.account_id
        if contradicts(known, news):
            _LOGGER.error(
                "order.contradiction",
                exc_info=OrderError(
                    f"The broker shows an order as '{news.state}' that is '{known.state}' in our records.",
                    code=ErrorCode.ORDER_UNKNOWN,
                ),
            )
            text = "The broker shows life in an order that had ended."
            await self._distrust(account_id, Finding(Problem.ENDED_ORDER, text, known.id))
            await self._end_ghost(await self._parts.brokers.of(account_id), known.id)
        try:
            order = await self._store.change(
                known.id, lambda now, traded: after(now, news, traded, self._clock.now()), message
            )
        except RecordsDifferError as error:
            _LOGGER.exception("order.trade_differs")
            await self._distrust(account_id, Finding(Problem.TRADE, error.message, known.id))
            return known
        await self.record_fills(account_id)
        return order

    async def _record_emergency(self, account_id: UUID, fill: Fill | None) -> None:
        """The watchdog closed something without our orders. The ledger has to know it."""
        if fill is None:
            return
        details = Details(fill.filled_at, "", new_trace_id(self._clock), purpose=Purpose.EMERGENCY)
        await self._parts.books.record_shared_fill(account_id, fill, details)

    async def _end_ghost(self, broker: BrokerPort, client_order_id: str) -> None:
        """Nobody waits for this order any more, so it must not be filled later."""
        try:
            await broker.cancel(client_order_id)
        except AppError:
            _LOGGER.exception("order.ghost_not_cancelled")

    async def _distrust(self, account_id: UUID, finding: Finding) -> None:
        """No new entries until the next clean comparison."""
        await self._store.save_check(Check(account_id, self._clock.now(), (finding,)))

    async def record_fills(self, account_id: UUID) -> None:
        """Brings every trade into the ledger, also those from before a stop."""
        for order, fill in await self._store.not_in_ledger(account_id):
            intent = order.intent
            details = Details(
                fill.filled_at,
                "",
                intent.trace_id,
                intent.strategy_version_id,
                entry_id=order.entry_id,
                purpose=intent.purpose,
            )
            try:
                await self._parts.books.record_fill(account_id, fill, details)
            except AppError as error:
                _LOGGER.exception("order.trade_not_recorded")
                if error.code is not ErrorCode.LEDGER_MISMATCH:
                    raise
                return
            await self._store.in_ledger(account_id, fill)

    # ---- care ----

    async def tick(self, account_id: UUID) -> None:
        """Every second: finish what was left open by a lost answer, a stop or a wish to cancel."""
        await self.record_fills(account_id)
        for order in await self._store.open(account_id):
            try:
                await self._care(order)
            except AppError:
                _LOGGER.warning("order.care_failed", exc_info=True)

    async def _care(self, order: SavedOrder) -> None:
        now, state = self._clock.now(), order.state
        if state is S.SUBMITTING and order.sent_at and now - order.sent_at > _STILL_SENDING:
            order = await self._move(order.id, S.UNKNOWN, "The application stopped while it was sending.")
        if order.state is S.UNKNOWN:
            await self._look_up(order, await self._parts.brokers.of(order.intent.account_id))
        elif state in {S.CREATED, S.APPROVED} and now - order.updated_at > _RESUME:
            await self._stop(order)
        elif state is S.WAITING_FOR_OWNER and now - order.updated_at > OWNER_TIME:
            await self._move(order.id, S.EXPIRED, "Nobody approved it in time.")
        elif order.cancel_asked and _may_tell(order, now):
            await self._stop(order)
        elif state is S.WAITING_FOR_OWNER and order.approved_by is not None:
            await self._decide(order)

    async def _look_up(self, order: SavedOrder, broker: BrokerPort) -> SavedOrder:
        """Ask the broker. Only two clear answers, some time apart, prove that it never had the order."""
        found = await broker.find(order.id)
        now = self._clock.now()
        if found is not None:
            for fill in await broker.fills(order.intent.account_id, order.created_at - _OVERLAP):
                if fill.client_order_id == order.id:
                    order = await self._apply(order, found, _of_fill(fill, found, now))
            return await self._apply(order, found, None)

        def missing(now_saved: SavedOrder, _: object) -> SavedOrder:
            if now_saved.state is not S.UNKNOWN:
                return now_saved
            if now_saved.missing_since is None:
                return replace(now_saved, missing_since=now)
            if now - now_saved.missing_since < _MISSING_FOR:
                return now_saved
            return move(now_saved, S.NOT_RECEIVED, now, "The broker never received this order.")

        return await self._change(order.id, missing)

    # ---- comparing with the broker ----

    async def is_check_due(self, account_id: UUID) -> bool:
        check = await self._store.last_check(account_id)
        if check is None:
            return True
        age = self._clock.now() - check.at
        return age >= (CHECK_EVERY if check.is_clean else _CHECK_AGAIN)

    async def lost(self, account_id: UUID, reason: str) -> None:
        """The connection broke. Entries wait for the first clean comparison after it is back."""
        await self._distrust(account_id, Finding(Problem.NOT_COMPARED, reason))

    async def reconcile(self, account_id: UUID) -> Check:
        """Look again before raising the alarm, because a trade may happen between two questions."""
        broker = await self._parts.brokers.of(account_id)
        findings = await self._compare(account_id, broker)
        for _ in range(_MORE_LOOKS):
            if not findings:
                break
            await self._parts.sleep(_SETTLE_SECONDS)
            before_that, findings = findings, await self._compare(account_id, broker)
            if findings == before_that:
                break
        for finding in findings:
            if finding.problem is Problem.ENDED_ORDER:
                await self._end_ghost(broker, finding.subject)
        check = Check(account_id, self._clock.now(), findings)
        before = await self._store.last_check(account_id)
        await self._store.save_check(check)
        if findings and (before is None or before.findings != findings):
            texts = "; ".join(f"{f.subject}: {f.text}" if f.subject else f.text for f in findings[:5])
            _LOGGER.error("orders.records_differ", exc_info=RecordsDifferError(texts))
        return check

    async def _compare(self, account_id: UUID, broker: BrokerPort) -> tuple[Finding, ...]:
        orders = await broker.open_orders(account_id)
        await self._catch_up(account_id, broker)
        account, positions = await broker.account(account_id), await broker.positions(account_id)
        saved = {order.id: order for order in await self._store.open(account_id)}
        for order in orders:
            known = await self._store.get(order.client_order_id)
            if known is not None and known.intent.account_id == account_id:
                saved[known.id] = known
        value = await self._parts.books.value(account_id)
        ours = Ours(
            orders=saved,
            positions=_positions(value),
            symbols={held.holder.instrument_id: held.symbol for held in value.held},
            cash=value.cash,
            fills_without_fees=value.fills_without_fees,
            open_futures_profit=_futures_profit(value),
            trades_not_in_ledger=len(await self._store.not_in_ledger(account_id)),
        )
        return compare(ours, Theirs(orders, positions, account))

    async def _catch_up(self, account_id: UUID, broker: BrokerPort) -> None:
        """Trades and changes that were missed while the connection was lost."""
        now = self._clock.now()
        last = await self._store.last_check(account_id, clean=True)
        since = last.at - _OVERLAP if last else now - _FIRST_LOOK_BACK
        waiting = await self._store.open(account_id)
        since = min([since, *(order.created_at for order in waiting)])
        for fill in await broker.fills(account_id, since):
            if is_emergency(fill.client_order_id):
                await self._record_emergency(account_id, fill)
                continue
            known = await self._store.get(fill.client_order_id)
            if known is not None and known.intent.account_id == account_id:
                found = await broker.find(fill.client_order_id)
                if found is not None:
                    await self._apply(known, found, _of_fill(fill, found, now))
        for order in await self._store.open(account_id):
            if order.state in AT_BROKER and order.state is not S.SUBMITTING:
                await self._look_up(order, broker)

    # ---- reading ----

    async def get(self, client_order_id: str) -> SavedOrder:
        found = await self._store.get(client_order_id)
        if found is None:
            raise OrderStateError("This order does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def open(self, account_id: UUID) -> list[SavedOrder]:
        return await self._store.open(account_id)

    async def newest(self, account_id: UUID, limit: int = 100) -> list[SavedOrder]:
        return await self._store.newest(account_id, limit)

    async def of_strategy(self, account_id: UUID, version_id: UUID, limit: int = 200) -> list[SavedOrder]:
        return await self._store.of_strategy(account_id, version_id, limit)

    async def unsettled(self, account_id: UUID) -> frozenset[str]:
        """Orders whose trades are not in the ledger yet. Their positions are not known for sure."""
        return await self._store.unsettled(account_id, self._clock.now() - _LONG_AGO)

    async def fills(self, client_order_id: str) -> list[Fill]:
        return await self._store.fills(client_order_id)

    async def story(self, client_order_id: str) -> list[OrderEvent]:
        await self.get(client_order_id)
        return await self._store.story(client_order_id)

    async def last_check(self, account_id: UUID) -> Check | None:
        return await self._store.last_check(account_id)

    async def _change(
        self, client_order_id: str, edit: Callable[[SavedOrder, tuple[Decimal, ...]], SavedOrder]
    ) -> SavedOrder:
        return await self._store.change(client_order_id, edit)

    async def _move(self, client_order_id: str, new: OrderState, reason: str = "") -> SavedOrder:
        return await self._change(
            client_order_id, lambda order, _: move(order, new, self._clock.now(), reason)
        )


def _may_tell(order: SavedOrder, now: datetime) -> bool:
    """A cancel is repeated, but not every second."""
    told = order.cancel_told_at
    return order.state is not S.SUBMITTING and (told is None or now - told > _CANCEL_AGAIN)


def _of_fill(fill: Fill, order: BrokerOrder, now: datetime) -> Message:
    """A trade that was asked for, and not sent as a message."""
    fees = "" if fill.fees is None else f"/{fill.fees}"
    return Message(f"asked/{fill.broker_fill_id}{fees}", now, order, fill)


def _futures_profit(value: AccountValue) -> Decimal:
    """What our ledger counts only when a future is closed (D-125)."""
    return sum(
        (h.open_profit for h in value.held if h.symbol.startswith("/") and h.open_profit is not None), _ZERO
    )
