"""Interactive Brokers through IB Gateway or TWS, paper account only.

Checked on 2026-12-27. These pages are the older official ones; the newer site refuses automatic reading:
- https://interactivebrokers.github.io/tws-api/initial_setup.html (ports of TWS, restart, weekly login)
- https://interactivebrokers.github.io/tws-api/cancel_order.html (only the same client ID may cancel)
- https://interactivebrokers.github.io/tws-api/open_orders.html
- https://interactivebrokers.github.io/tws-api/order_submission.html (what each state means)
- https://interactivebrokers.github.io/tws-api/executions_commissions.html (since midnight, corrections)
- https://interactivebrokers.github.io/tws-api/account_updates.html
- https://interactivebrokers.github.io/tws-api/spread_contracts.html
- https://interactivebrokers.github.io/tws-api/message_codes.html
"""

import asyncio
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from math import gcd
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from ib_async import IB, BarData, ComboLeg, Contract, Order, StartupFetch, TagValue, Trade
from ib_async import Fill as Execution
from ib_async.wrapper import RequestError

from quantdesk.brokers.capabilities import Capabilities, reducing, refuse_impossible
from quantdesk.brokers.errors import (
    BrokerDownError,
    BrokerLoginError,
    BrokerRejectedError,
    ConnectionSettingsError,
)
from quantdesk.brokers.models import BrokerAccount, BrokerOrder, BrokerPosition, BrokerUpdate, Submission
from quantdesk.brokers.ports import Approved, InstrumentBook
from quantdesk.brokers.rate_limit import BrokerCalls, Need
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Fill, Leg, Mode, OrderState, Side
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind, OptionName

PAPER_PORTS = {7497: "TWS", 4002: "IB Gateway"}
"""Every other port is refused, also the live ones 7496 and 4001. The ports of the gateway are UNVERIFIED."""
_PAPER_ACCOUNT = re.compile(r"DU[0-9]{3,12}")
"""Paper accounts begin with DU (UNVERIFIED). Any other account is refused, which is the safe side."""
_CALLS_A_SECOND, _KEPT_FREE = 40, 15
"""They allow 50 a second."""
_SECONDS, _ANSWER_SECONDS = 15, 10
_LOGIN_AFTER = timedelta(minutes=10)
"""The daily restart takes a few minutes. After this time a person has to look (my choice)."""
_LONGEST_ID = 40
_MOST_LEGS = 4
_CUT_OFF, _BACK = {1100, 2110}, {1101, 1102}
_NO_CONTRACT = 200
_PRICE_SEAT, _HISTORY_SEAT = 13, 14
"""Programs that only read, see `Program` in the wiring."""
_REFUSED = 201
_IN_USE = 326
_AT_START = StartupFetch.POSITIONS | StartupFetch.ORDERS_OPEN | StartupFetch.ACCOUNT_UPDATES
_NOTHING = StartupFetch(0)
_ZERO, _ONE = Decimal(0), Decimal(1)
_WORKING = {
    "ApiPending", "PendingSubmit", "PreSubmitted", "Submitted", "PendingCancel", "ValidationError",
}  # fmt: skip
_ENDED = {
    "Filled": OrderState.FILLED,
    "Cancelled": OrderState.CANCELLED,
    "ApiCancelled": OrderState.CANCELLED,
    "Inactive": OrderState.REJECTED,
}

type Learn = Callable[[UUID, str], Awaitable[None]]
type News = tuple[Trade, Execution | None] | BrokerDownError


async def forget(instrument_id: UUID, number: str) -> None:
    """The adapter remembers it for itself."""


def paper_gateway(address: str) -> tuple[str, int]:
    """The live ports are never used. Turning them on is the owner's decision in task T105."""
    host, _, port = address.strip().rpartition(":")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or port not in {str(number) for number in PAPER_PORTS}:
        raise ConnectionSettingsError(
            "Only the paper ports of Interactive Brokers can be used: 7497 and 4002."
        )
    return host, int(port)


async def sign_in(
    ib: IB, place: tuple[str, int], client_id: int, account: str, fetch: StartupFetch = _NOTHING
) -> None:
    """Connect, and leave at once if this is not the login of the paper account."""
    ib.RaiseRequestErrors = True
    try:
        await ib.connectAsync(
            *place, clientId=client_id, timeout=_SECONDS, account=account, raiseSyncErrors=True,
            fetchFields=fetch,
        )  # fmt: skip
    except OSError as error:
        if str(_IN_USE) in str(error):
            raise BrokerDownError("Another program uses this connection to IB Gateway already.") from error
        raise
    accounts = ib.managedAccounts()
    if account not in accounts or not all(_PAPER_ACCOUNT.fullmatch(one) for one in accounts):
        ib.disconnect()
        raise BrokerLoginError(
            "IB Gateway is not logged in to this paper account.",
            action="Log in to the paper account in IB Gateway, not to the live one.",
        )


def read_account(login: Mapping[str, str]) -> str:
    account = login.get("account", "").strip().upper()
    if set(login) != {"account"} or not _PAPER_ACCOUNT.fullmatch(account):
        raise ConnectionSettingsError("Give the number of your paper account. It begins with DU.")
    return account


class IbkrGateway:
    """Opens a connection to IB Gateway that only reads."""

    RaiseRequestErrors = True

    def __init__(self, login: Callable[[], Awaitable[Mapping[str, str]]], address: str) -> None:
        self._login = login
        self._address = address
        self._ib: IB | None = None
        self._turn = asyncio.Lock()

    async def reach(self, seat: int = _PRICE_SEAT) -> IB:
        ib = IB()
        await sign_in(ib, paper_gateway(self._address), seat, read_account(await self._login()))
        return ib

    async def reqHistoricalDataAsync(
        self, contract: Contract, *details: Any, timeout: float
    ) -> list[BarData]:
        async with self._turn:
            if self._ib is None or not self._ib.isConnected():
                self._ib = await self.reach(_HISTORY_SEAT)
        ask: Any = self._ib.reqHistoricalDataAsync
        return list(await ask(contract, *details, timeout=timeout))

    def close(self) -> None:
        if self._ib is not None:
            self._ib.disconnect()


class Contracts:
    """Their number for each of our instruments. What is new is looked up once, and must be clear."""

    def __init__(self, items: InstrumentBook, learn: Learn = forget) -> None:
        self._items = items
        self._learn = learn
        self._numbers: dict[UUID, int] = {}

    async def of(self, ib: IB, instrument_id: UUID) -> Contract:
        item = await self._items.get(instrument_id)
        exchange = item.exchange if item.kind is Kind.FUTURE else "SMART"
        return Contract(conId=await self.number(ib, item), exchange=exchange, currency=item.currency)

    async def number(self, ib: IB, item: Instrument) -> int:
        if item.id not in self._numbers:
            try:
                self._numbers[item.id] = int(await self._items.symbol(item.id))
            except InstrumentNotFoundError:
                found = await self._look_up(ib, item)
                await self._learn(item.id, str(found))
                self._numbers[item.id] = found
        return self._numbers[item.id]

    async def _look_up(self, ib: IB, item: Instrument) -> int:
        try:
            details = await ib.reqContractDetailsAsync(_described(item))
        except RequestError as error:
            if error.code != _NO_CONTRACT:
                raise
            details = []
        found = {d.contract.conId for d in details if d.contract is not None and _fits(d.contract, item)}
        if len(found) != 1:
            raise BrokerRejectedError(
                f"Interactive Brokers does not know exactly one contract for {item.symbol}."
            )
        return found.pop()

    async def find(self, number: int) -> UUID | None:
        for instrument_id, known in self._numbers.items():
            if known == number:
                return instrument_id
        item = await self._items.find(str(number))
        if item is None:
            return None
        self._numbers[item.id] = number
        return item.id


def _described(item: Instrument) -> Contract:
    if item.kind is Kind.FUTURE:
        return Contract(
            secType="FUT",
            localSymbol=item.symbol.removeprefix("/"),
            exchange=item.exchange,
            currency=item.currency,
        )
    if item.kind is Kind.OPTION and item.expiry and item.strike and item.right:
        return Contract(
            secType="OPT", symbol=OptionName.parse(item.symbol).root, exchange="SMART",
            currency=item.currency,
            lastTradeDateOrContractMonth=f"{item.expiry:%Y%m%d}", strike=float(item.strike),
            right=item.right.value, multiplier=f"{item.multiplier.normalize():f}",
        )  # fmt: skip
    return Contract(
        secType="STK", symbol=item.symbol.replace(".", " "), exchange="SMART", currency=item.currency,
        primaryExchange=item.exchange,
    )  # fmt: skip


def _fits(found: Contract, item: Instrument) -> bool:
    """A future with another size would be another contract."""
    return found.currency == item.currency and Decimal(found.multiplier or 1) == item.multiplier


class IbkrBroker:
    def __init__(
        self,
        account_id: UUID,
        login: Mapping[str, str],
        clock: Clock,
        items: InstrumentBook,
        *,
        address: str,
        client_id: int,
        learn: Learn = forget,
        make: Callable[[], IB] = IB,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if client_id <= 0:
            raise ValueError("the client ID 0 would also get the orders that a person makes by hand")
        self._host, self._port = paper_gateway(address)
        self._number = read_account(login)
        self._account = account_id
        self._clock = clock
        self._items = items
        self._client_id = client_id
        self._contracts = Contracts(items, learn)
        self._ib = make()
        self._ib.errorEvent += self._on_error
        self._ib.disconnectedEvent += self._on_end
        self._turn, self._sending = asyncio.Lock(), asyncio.Lock()
        self._cut_off = False
        self._down_since: datetime | None = None
        self._listeners: set[asyncio.Queue[News]] = set()
        self._calls = BrokerCalls(
            "Interactive Brokers", clock, calls=_CALLS_A_SECOND, period=timedelta(seconds=1),
            kept_free=_KEPT_FREE, sleep=sleep,
        )  # fmt: skip

    # ---- the connection ----

    async def _ready(self) -> IB:
        async with self._turn:
            if not self._ib.isConnected():
                await self._connect()
            if self._cut_off:
                raise BrokerDownError("IB Gateway has no connection to Interactive Brokers.")
            return self._ib

    async def _connect(self) -> None:
        self._cut_off = False
        try:
            await sign_in(self._ib, (self._host, self._port), self._client_id, self._number, _AT_START)
        except OSError as error:  # also when it takes too long
            raise self._not_reached() from error
        self._down_since = None

    def _not_reached(self) -> BrokerDownError | BrokerLoginError:
        now = self._clock.now()
        self._down_since = self._down_since or now
        if now - self._down_since < _LOGIN_AFTER:
            return BrokerDownError(
                "IB Gateway does not answer.",
                action="It restarts once a day. It is tried again automatically.",
            )
        return BrokerLoginError(
            "IB Gateway has not answered for more than 10 minutes. It may need its weekly login.",
            action="Open IB Gateway and log in to the paper account.",
        )

    def _on_error(self, _: int, code: int, *__: object) -> None:
        if code in _CUT_OFF:
            self._cut_off = True
            self._tell(BrokerDownError("IB Gateway lost its connection to Interactive Brokers."))
        elif code in _BACK:
            self._cut_off = False

    def _on_end(self) -> None:
        self._tell(BrokerDownError("The connection to IB Gateway was lost."))

    def _tell(self, news: News) -> None:
        for listener in self._listeners:
            listener.put_nowait(news)

    async def _ask[T](self, question: Callable[[IB], Awaitable[T]], need: Need = Need.NORMAL) -> T:
        async def once() -> T:
            ib = await self._ready()
            try:
                async with asyncio.timeout(_SECONDS):
                    return await question(ib)
            except TimeoutError as error:
                ib.disconnect()  # a late answer could be taken for the next one
                raise BrokerDownError("IB Gateway does not answer.") from error
            except OSError as error:
                raise BrokerDownError("The connection to IB Gateway was lost.") from error
            except RequestError as error:
                raise BrokerDownError(
                    f"IB Gateway did not answer the question (error {error.code})."
                ) from error

        return await self._calls.run(once, need)

    def _check(self, account_id: UUID) -> None:
        if account_id != self._account:
            raise BrokerRejectedError("This connection belongs to another account.")

    # ---- the account ----

    async def capabilities(self, account_id: UUID) -> Capabilities:
        self._check(account_id)
        return Capabilities(
            frozenset(Kind),
            most_legs=_MOST_LEGS,
            can_replace=False,
            can_short=True,
            longest_client_id=_LONGEST_ID,
            notes=(
                "Paper account. IB Gateway must be running and logged in. It asks for a login every week.",
                "The permissions of the account are only known when an order is sent.",
            ),
        )

    async def account(self, account_id: UUID) -> BrokerAccount:
        self._check(account_id)

        async def read(ib: IB) -> dict[str, tuple[str, str]]:
            return {
                value.tag: (value.value, value.currency)
                for value in ib.accountValues(self._number)
                if value.tag in {"NetLiquidation", "TotalCashValue", "accountReady"}
            }

        found = await self._ask(read)
        with _Readable():
            (equity, currency), (cash, other) = found["NetLiquidation"], found["TotalCashValue"]
            if currency != other:
                raise ValueError("two currencies")
            if found.get("accountReady", ("true", ""))[0] == "false":
                raise BrokerDownError("Interactive Brokers is resetting. Its numbers may be old.")
            return BrokerAccount(
                account_id, _number(equity), _number(cash), currency, trading_blocked=False,
                as_of=self._clock.now(), reason="",
            )  # fmt: skip

    async def positions(self, account_id: UUID) -> Sequence[BrokerPosition]:
        self._check(account_id)
        rows = await self._ask(lambda ib: ib.reqPositionsAsync(), Need.URGENT)
        # This list has no prices. The other one has, but it may be up to three minutes old.
        prices = {item.contract.conId: item.marketPrice for item in self._ib.portfolio(self._number)}
        found = []
        with _Readable():
            for row in rows:
                size = _number(row.position or 0)
                if row.account != self._number or size == 0:
                    continue
                contract = row.contract
                shown = prices.get(contract.conId)
                price = None if shown is None else _number(shown)
                paid = (
                    None if row.avgCost is None else _number(row.avgCost) / _number(contract.multiplier or 1)
                )
                found.append(
                    BrokerPosition(
                        await self._contracts.find(contract.conId), contract.localSymbol or contract.symbol,
                        size, paid, price if price is not None and price > 0 else None,
                    )
                )  # fmt: skip
        return found

    # ---- sending ----

    async def submit(self, order: Approved, client_order_id: str) -> Submission:
        intent = order.intent
        self._check(intent.account_id)
        if intent.mode is not Mode.PAPER:
            raise BrokerRejectedError("Only paper orders are sent to Interactive Brokers.")
        return await self._send(intent.legs, intent.limit_price, client_order_id, Need.NORMAL)

    async def _send(
        self, legs: tuple[Leg, ...], limit: Decimal | None, client_order_id: str, need: Need
    ) -> Submission:
        items = {leg.instrument_id: await self._items.get(leg.instrument_id) for leg in legs}
        refuse_impossible(await self.capabilities(self._account), legs, limit, items, client_order_id)
        if len(legs) > 1 and any(item.kind is not Kind.OPTION for item in items.values()):
            raise BrokerRejectedError("Only options are combined with each other here.")
        async with self._sending:  # they do not refuse the same ID twice, so we do
            known = await self.find(client_order_id)
            if known is not None:
                return Submission(client_order_id, known.broker_order_id, known.state)
            contract = await self._ask(lambda ib: self._contract(ib, legs, items), need)
            order = Order(
                action=legs[0].side.value.upper() if len(legs) == 1 else "BUY",
                totalQuantity=_units(legs), orderType="LMT", lmtPrice=limit, tif="DAY", outsideRth=False,
                orderRef=client_order_id, account=self._number, transmit=True,
                smartComboRoutingParams=[TagValue("NonGuaranteed", "0")] if len(legs) > 1 else [],
            )  # fmt: skip
            trade = await self._ask(lambda ib: _place(ib, contract, order), need)
        found = await self._order(trade)
        return Submission(client_order_id, found.broker_order_id, found.state)

    async def _contract(self, ib: IB, legs: tuple[Leg, ...], items: Mapping[UUID, Instrument]) -> Contract:
        """Like ours, the price of a combined order is for one unit: above zero we pay, below zero we get."""
        if len(legs) == 1:
            return await self._contracts.of(ib, legs[0].instrument_id)
        units, first = _units(legs), items[legs[0].instrument_id]
        parts = [
            ComboLeg(
                conId=await self._contracts.number(ib, items[leg.instrument_id]),
                ratio=int(leg.quantity / units), action=leg.side.value.upper(), exchange="SMART",
            )
            for leg in legs
        ]  # fmt: skip
        root = OptionName.parse(first.symbol).root
        return Contract(
            secType="BAG", symbol=root, exchange="SMART", currency=first.currency, comboLegs=parts
        )

    async def reduce_position(
        self, account_id: UUID, instrument_id: UUID, quantity: Decimal, limit: Decimal, client_order_id: str
    ) -> Submission:
        self._check(account_id)
        known = await self.find(client_order_id)
        if known is not None:
            return Submission(client_order_id, known.broker_order_id, known.state)
        held = {item.instrument_id: item.quantity for item in await self.positions(account_id)}
        working = await self.open_orders(account_id)
        side, size = reducing(held.get(instrument_id, _ZERO), working, instrument_id, quantity)
        leg = Leg(instrument_id, side, size, opens_position=False)
        return await self._send((leg,), limit, client_order_id, Need.URGENT)

    async def cancel(self, client_order_id: str) -> None:
        trade = await self._trade(client_order_id)
        if trade is None or trade.orderStatus.status in _ENDED:
            return
        if trade.order.clientId != self._client_id:
            raise BrokerRejectedError("Only the program that sent this order can cancel it.")

        async def stop(ib: IB) -> None:
            ib.cancelOrder(trade.order)

        await self._ask(stop, Need.URGENT)

    async def cancel_all(self, account_id: UUID) -> None:
        """All open orders of this login, also those of other programs and those made by hand."""
        self._check(account_id)

        async def stop(ib: IB) -> None:
            ib.reqGlobalCancel()

        await self._ask(stop, Need.URGENT)

    async def replace(self, client_order_id: str, new_limit: Decimal) -> Submission:
        raise BrokerRejectedError("This order is not changed. Cancel it and send a new one.")

    # ---- orders and trades ----

    async def find(self, client_order_id: str) -> BrokerOrder | None:
        trade = await self._trade(client_order_id)
        return None if trade is None else await self._order(trade)

    async def _trade(self, client_order_id: str) -> Trade | None:
        """In the open orders, in our own of this connection, or in those that ended."""

        async def read(ib: IB) -> Trade | None:
            for trades in (
                await ib.reqAllOpenOrdersAsync(),
                self._own(ib),
                await ib.reqCompletedOrdersAsync(False),
            ):
                for trade in trades:
                    if self._name(trade) == client_order_id:
                        return trade
            rows = await ib.reqExecutionsAsync()
            if any(row.execution.orderRef == client_order_id for row in rows):
                raise BrokerDownError("Interactive Brokers shows trades of this order, but not the order.")
            return None

        return await self._ask(read, Need.URGENT)

    def _own(self, ib: IB) -> list[Trade]:
        return [trade for trade in ib.trades() if trade.order.clientId == self._client_id]

    def _name(self, trade: Trade) -> str:
        """An order that a person made has no ID of ours."""
        return trade.order.orderRef or f"ib-{trade.order.permId}"

    async def open_orders(self, account_id: UUID) -> Sequence[BrokerOrder]:
        self._check(account_id)
        rows = await self._ask(lambda ib: ib.reqAllOpenOrdersAsync(), Need.URGENT)
        found = [await self._order(row) for row in rows if row.order.account in {"", self._number}]
        return [order for order in found if order.is_open]

    async def _order(self, trade: Trade) -> BrokerOrder:
        order, status = trade.order, trade.orderStatus
        with _Readable():
            done = _number(status.filled or order.filledQuantity or 0)
            size = max(_number(order.totalQuantity or 0), done) or _ONE
            if status.status == "Filled":
                done = size
            legs, filled = [], []
            for number, side, ratio in _parts(trade):
                known = await self._contracts.find(number)
                instrument_id = known or uuid5(NAMESPACE_URL, f"ibkr:{number}")
                legs.append(Leg(instrument_id, side, size * ratio, opens_position=True))
                filled.append(done * ratio)
            return BrokerOrder(
                self._name(trade), str(status.permId or order.permId or order.orderId), tuple(legs),
                order.lmtPrice, _state(trade, done), tuple(filled), self._clock.now(), _reason(trade),
            )  # fmt: skip

    async def fills(self, account_id: UUID, since: datetime) -> Sequence[Fill]:
        """They keep only the trades since midnight."""
        self._check(account_id)
        rows = await self._ask(lambda ib: ib.reqExecutionsAsync())
        found = {}
        for row in sorted(rows, key=lambda one: one.execution.execId):
            fill = await self._fill(row)
            if fill is not None and fill.filled_at >= since:
                found[fill.broker_fill_id] = fill  # a correction takes the place of the first one
        return sorted(found.values(), key=lambda fill: (fill.filled_at, fill.broker_fill_id))

    async def _fill(self, row: Execution) -> Fill | None:
        """A combined order also has a row for the whole. Only the rows of its legs count."""
        done, report = row.execution, row.commissionReport
        if done.acctNumber != self._number or row.contract.secType == "BAG":
            return None
        with _Readable():
            if done.time.utcoffset() is None:
                raise ValueError("a time without a zone")
            fees = report.commissionAndFees
            number = row.contract.conId
            return Fill(
                f"{done.execId.rpartition('.')[0] or done.execId}/{number}",
                done.orderRef or f"ib-{done.permId}",
                await self._contracts.find(number) or uuid5(NAMESPACE_URL, f"ibkr:{number}"),
                {"BOT": Side.BUY, "SLD": Side.SELL}[done.side],
                _number(done.shares), _number(done.price), None if fees is None else _number(fees),
                done.time.astimezone(UTC),
            )  # fmt: skip

    # ---- messages ----

    async def updates(self, account_id: UUID) -> AsyncGenerator[BrokerUpdate | None]:
        """First everything of today, because a part may have come while nobody listened."""
        self._check(account_id)
        waiting: asyncio.Queue[News] = asyncio.Queue()

        def on_order(trade: Trade) -> None:
            waiting.put_nowait((trade, None))

        def on_fill(trade: Trade, row: Execution, *_: object) -> None:
            waiting.put_nowait((trade, row))

        async def read(ib: IB) -> list[tuple[Trade, Execution | None]]:
            trades = [*self._own(ib), *await ib.reqCompletedOrdersAsync(False)]
            by_order = {trade.order.permId: trade for trade in trades}
            rows = await ib.reqExecutionsAsync()
            known = [(by_order[r.execution.permId], r) for r in rows if r.execution.permId in by_order]
            return [*((trade, None) for trade in by_order.values()), *known]

        ib, told = self._ib, set[str]()
        await self._ask(lambda _: asyncio.sleep(0), Need.URGENT)
        self._listeners.add(waiting)
        ib.orderStatusEvent += on_order
        ib.execDetailsEvent += on_fill
        ib.commissionReportEvent += on_fill
        try:
            yield None
            for trade, row in await self._ask(read, Need.URGENT):
                waiting.put_nowait((trade, row))
            while True:
                news = await waiting.get()
                if isinstance(news, BrokerDownError):
                    raise news
                update = await self._update(*news)
                if update is not None and update.event_id not in told:
                    told.add(update.event_id)
                    yield update
        finally:
            self._listeners.discard(waiting)
            ib.orderStatusEvent -= on_order
            ib.execDetailsEvent -= on_fill
            ib.commissionReportEvent -= on_fill

    async def _update(self, trade: Trade, row: Execution | None) -> BrokerUpdate | None:
        if trade.orderStatus.status == "Disconnected":
            return None  # that is no news about the order
        order = await self._order(trade)
        if row is None:
            return BrokerUpdate(f"order/{order.broker_order_id}/{order.state}/{sum(order.filled)}", order)
        fill = await self._fill(row)
        return None if fill is None else BrokerUpdate(f"fill/{row.execution.execId}/{fill.fees}", order, fill)

    async def close(self) -> None:
        with suppress(OSError):
            self._ib.disconnect()


# ---- small helpers ----


class _Readable:
    """An answer in another form is no answer. Nothing is guessed."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        if isinstance(error, KeyError | ValueError | TypeError | AttributeError | InvalidOperation):
            raise BrokerDownError("Interactive Brokers sent an answer that cannot be read.") from error


async def _place(ib: IB, contract: Contract, order: Order) -> Trade:
    """Wait for a clear yes or no. Without one the order may exist."""
    changed = asyncio.Event()

    def on_change(_: Trade) -> None:
        changed.set()

    trade = ib.placeOrder(contract, order)
    trade.statusEvent += on_change
    try:
        while True:
            state = trade.orderStatus.status
            if state == "Disconnected":
                raise BrokerDownError("The connection was lost while the order was sent.")
            if state in _ENDED and state != "Filled" and not trade.orderStatus.filled:
                if state == "Inactive":  # it could still come to life
                    ib.cancelOrder(order)
                raise BrokerRejectedError(f"Interactive Brokers refused: {_reason(trade) or state}.")
            if state in _ENDED or (state in _WORKING - {"PendingSubmit", "ApiPending"} and trade.serverOrder):
                return trade
            changed.clear()
            try:
                await asyncio.wait_for(changed.wait(), _ANSWER_SECONDS)
            except TimeoutError:
                if trade.serverOrder is not None and trade.orderStatus.permId:
                    return trade  # they have it, but the exchange is closed
                raise BrokerDownError("IB Gateway did not say whether it has this order.") from None
    finally:
        trade.statusEvent -= on_change


def _units(legs: tuple[Leg, ...]) -> Decimal:
    return legs[0].quantity if len(legs) == 1 else Decimal(gcd(*(int(leg.quantity) for leg in legs)))


def _parts(trade: Trade) -> list[tuple[int, Side, Decimal]]:
    """Each leg with its contract number, side, and quantity in one unit."""
    whole = {"BUY": Side.BUY, "SELL": Side.SELL, "SSHORT": Side.SELL}[trade.order.action]
    if trade.contract.secType != "BAG":
        return [(trade.contract.conId, whole, _ONE)]
    other = Side.SELL if whole is Side.BUY else Side.BUY
    legs = trade.contract.comboLegs or []
    if not legs:
        raise ValueError("a combined order without legs")
    return [(leg.conId, whole if leg.action == "BUY" else other, Decimal(leg.ratio)) for leg in legs]


def _state(trade: Trade, done: Decimal) -> OrderState:
    status = trade.orderStatus.status
    if status in _ENDED:
        refused = status == "Cancelled" and not done and any(e.errorCode == _REFUSED for e in trade.log)
        return OrderState.REJECTED if refused else _ENDED[status]
    if status == "Disconnected":
        raise BrokerDownError("The connection to IB Gateway was lost.")
    if status not in _WORKING:
        raise ValueError(f"unknown status {status}")
    return OrderState.PARTLY_FILLED if done else OrderState.ACCEPTED


def _reason(trade: Trade) -> str:
    texts = [entry.message for entry in trade.log if entry.errorCode]
    return texts[-1][:200] if texts else ""


def _number(value: object) -> Decimal:
    found = Decimal(str(value))
    if not found.is_finite():
        raise ValueError("not a finite number")
    return found
