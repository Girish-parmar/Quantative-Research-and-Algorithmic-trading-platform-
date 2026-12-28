"""IB Gateway for tests, below the real `ib-async` library. No real account was recorded.

It answers with the callbacks that the official pages describe (tws-api, read on 2026-12-27).
"""

import asyncio
import copy
from dataclasses import dataclass, field
from decimal import Decimal as D
from functools import partial
from itertools import count
from typing import Any

from ib_async import IB, CommissionReport, Contract, ContractDetails, Execution, Order, OrderState
from ib_async.client import Client

from quantdesk.core.clock import SimulatedClock

ACCOUNT_NUMBER = "DU1234567"


@dataclass
class Working:
    """One order at the broker."""

    client: int
    number: int
    contract: Contract
    order: Order
    status: str = "Submitted"
    filled: D = D(0)

    @property
    def is_open(self) -> bool:
        return self.status in {"Submitted", "PreSubmitted", "PendingSubmit"}


@dataclass
class Gateway:
    clock: SimulatedClock
    known: dict[str, Contract]
    """The contract of each symbol."""
    cash: D = D(100_000)
    accounts: list[str] = field(default_factory=lambda: [ACCOUNT_NUMBER])
    orders: list[Working] = field(default_factory=list)
    trades: list[tuple[Contract, Execution, D | None]] = field(default_factory=list)
    held: dict[int, D] = field(default_factory=dict)
    prices: dict[int, tuple[D, D, int]] = field(default_factory=dict)
    sessions: list["Session"] = field(default_factory=list)
    addresses: list[tuple[str, int, int]] = field(default_factory=list)
    down: bool = False
    silent: bool = False
    lose_reply: bool = False
    refuse: tuple[str, int, str] | None = None
    fees: bool = True
    shows_prices: bool = True
    values: dict[str, str] = field(default_factory=dict)
    first_status: str = "Submitted"
    lookups: int = 0
    ids: Any = field(default_factory=lambda: count(7001))
    at_market_data: Any = None
    price_kinds: list[int] = field(default_factory=list)

    def make(self) -> IB:
        ib = IB()
        session = Session(self, ib)
        session.apiEnd += ib.disconnectedEvent
        ib.client = session
        return ib

    def item(self, number: int) -> Contract:
        return next(c for c in self.known.values() if c.conId == number)

    def restart(self) -> None:
        """The connection of everybody is gone, and it does not answer."""
        self.down = True
        for session in list(self.sessions):
            session.disconnect()

    # ---- the market ----

    def quote(self, number: int, bid: str, ask: str, size: int) -> None:
        self.prices[number] = D(bid), D(ask), size
        for one in [o for o in self.orders if o.is_open]:
            self._match(one)

    def _legs(self, one: Working) -> list[tuple[int, int]]:
        sign = 1 if one.order.action == "BUY" else -1
        if one.contract.secType != "BAG":
            return [(one.contract.conId, sign)]
        return [
            (leg.conId, sign * leg.ratio * (1 if leg.action == "BUY" else -1))
            for leg in one.contract.comboLegs
        ]

    def _match(self, one: Working) -> None:
        legs = self._legs(one)
        if any(number not in self.prices for number, _ in legs):
            return
        price = sum((many * self.prices[n][1 if many > 0 else 0] for n, many in legs), D(0))
        limit = (one.order.lmtPrice or D(0)) * (1 if one.order.action == "BUY" else -1)
        size = min((one.order.totalQuantity or D(0)) - one.filled, *(D(self.prices[n][2]) for n, _ in legs))
        if price <= limit and size > 0:
            self.fill(one, size)

    def fill(self, one: Working, size: D) -> None:
        one.filled += size
        one.status = "Filled" if one.filled >= (one.order.totalQuantity or 0) else "Submitted"
        base = f"0000e0d5.{len(self.trades):08x}"
        if one.contract.secType == "BAG":
            self._trade(one, one.contract, f"{base}.01.01", size, D(one.order.lmtPrice or 0), None)
        for part, (number, many) in enumerate(self._legs(one), 2):
            contract, (bid, ask, _) = self.item(number), self.prices[number]
            price = ask if many > 0 else bid
            self.held[number] = self.held.get(number, D(0)) + many * size
            fee = D("0.35") if self.fees else None
            self.cash -= many * size * price * D(contract.multiplier or 1) + (fee or D(0))
            self._trade(one, contract, f"{base}.0{part}.01", many * size, price, fee)
        self.tell(one)

    def _trade(self, one: Working, contract: Contract, name: str, many: D, price: D, fee: D | None) -> None:
        done = Execution(
            execId=name, time=self.clock.now(), acctNumber=self.accounts[0], exchange="SMART",
            side="BOT" if many > 0 else "SLD", shares=abs(many), price=price, permId=one.order.permId,
            clientId=one.client, orderId=one.number, orderRef=one.order.orderRef,
        )  # fmt: skip
        self.trades.append((contract, done, fee))
        for session in self.sessions:
            if session.clientId == one.client:
                session.wrapper.execDetails(-1, copy.copy(contract), copy.copy(done))
                session.report(name, fee)

    # ---- orders ----

    def add(self, client: int, number: int, contract: Contract, order: Order) -> Working:
        order = copy.copy(order)
        order.permId, order.clientId, order.orderId = next(self.ids), client, number
        one = Working(client, number, copy.copy(contract), order, self.first_status)
        self.orders.append(one)
        return one

    def tell(self, one: Working) -> None:
        for session in self.sessions:
            if session.clientId == one.client:
                session.show(one)

    def error(self, code: int, text: str, number: int = -1) -> None:
        for session in list(self.sessions):
            session.wrapper.error(number, code, text, "")


class Session(Client):
    """The part of `ib-async` that would write to the network."""

    def __init__(self, gateway: Gateway, ib: IB) -> None:
        super().__init__(ib.wrapper)
        self.gateway = gateway

    async def connectAsync(self, host: str, port: int, clientId: int, timeout: float | None = 2.0) -> None:
        box = self.gateway
        box.addresses.append((host, port, clientId))
        if box.down:
            raise ConnectionRefusedError
        if any(other.clientId == clientId for other in box.sessions):
            raise ConnectionError("326: Unable to connect as the client id is already in use.")
        self.clientId, self.connState, self._apiReady = clientId, Client.CONNECTED, True
        self._accounts, self._reqIdSeq = list(box.accounts), 1
        self.wrapper.managedAccounts(",".join(box.accounts))
        box.sessions.append(self)

    def disconnect(self) -> None:
        if self in self.gateway.sessions:
            self.gateway.sessions.remove(self)
        super().disconnect()  # type: ignore[no-untyped-call]

    def _request(self, *given: Any) -> None:
        raise AssertionError(f"this question is not expected: {given}")

    # ---- what the adapter asks ----

    def reqConfig(self, reqId: int) -> None:
        self.wrapper.error(reqId, 321, "Error validating request", "")

    def reqPositions(self) -> None:
        if self.gateway.silent:
            return
        for number, many in self.gateway.held.items():
            contract = copy.copy(self.gateway.item(number))
            cost = D(100) * D(contract.multiplier or 1)
            self.wrapper.position(self.gateway.accounts[0], contract, many, cost)
        self.wrapper.positionEnd()

    def reqAccountUpdates(self, subscribe: bool, acctCode: str) -> None:
        self.values()
        self.wrapper.accountDownloadEnd(acctCode)

    def values(self) -> None:
        box = self.gateway
        rows = {"NetLiquidation": str(box.cash), "TotalCashValue": str(box.cash), "accountReady": "true"}
        for tag, value in (rows | box.values).items():
            currency = "" if tag == "accountReady" else "USD"
            self.wrapper.updateAccountValue(tag, value, currency, box.accounts[0])
        for number, many in box.held.items():
            bid, ask, _ = box.prices[number]
            price = (bid + ask) / 2 if box.shows_prices else None
            contract = copy.copy(box.item(number))
            self.wrapper.updatePortfolio(contract, many, price, None, None, None, None, box.accounts[0])

    def reqOpenOrders(self) -> None:
        self._open(self.clientId)

    def reqAllOpenOrders(self) -> None:
        self._open(None)

    def _open(self, client: int | None) -> None:
        for one in self.gateway.orders:
            if one.is_open and client in {None, one.client}:
                self.show(one)
        self.wrapper.openOrderEnd()

    def show(self, one: Working) -> None:
        order = copy.copy(one.order)
        left = (order.totalQuantity or D(0)) - one.filled
        self.wrapper.openOrder(one.number, copy.copy(one.contract), order, OrderState(status=one.status))
        self.wrapper.orderStatus(
            one.number, one.status, one.filled, left, None, order.permId, 0, None, one.client, ""
        )
        self.values()

    def reqCompletedOrders(self, apiOnly: bool) -> None:
        for one in self.gateway.orders:
            if not one.is_open:
                order = copy.copy(one.order)
                order.filledQuantity = one.filled
                state = OrderState(status=one.status, completedStatus=one.status)
                self.wrapper.completedOrder(copy.copy(one.contract), order, state)
        self.wrapper.completedOrdersEnd()

    def reqExecutions(self, reqId: int, execFilter: object) -> None:
        for contract, done, fee in self.gateway.trades:
            self.wrapper.execDetails(reqId, copy.copy(contract), copy.copy(done))
            self.report(done.execId, fee)
        self.wrapper.execDetailsEnd(reqId)

    def report(self, name: str, fee: D | None) -> None:
        if fee is not None:
            self.wrapper.commissionReport(
                CommissionReport(execId=name, commissionAndFees=fee, currency="USD")
            )

    def reqContractDetails(self, reqId: int, contract: Contract) -> None:
        self.gateway.lookups += 1
        found = [
            c for c in self.gateway.known.values()
            if (c.secType, c.right, c.strike, c.lastTradeDateOrContractMonth)
            == (contract.secType, contract.right, contract.strike, contract.lastTradeDateOrContractMonth)
            and (c.symbol == contract.symbol or c.localSymbol == contract.localSymbol != "")
        ]  # fmt: skip
        for one in found:
            self.wrapper.contractDetails(reqId, ContractDetails(contract=copy.copy(one)))
        if found:
            self.wrapper.contractDetailsEnd(reqId)
        else:
            self.wrapper.error(reqId, 200, "No security definition has been found for the request", "")

    def placeOrder(self, orderId: int, contract: Contract, order: Order) -> None:
        box = self.gateway
        if box.refuse is not None:
            (status, code, text), box.refuse = box.refuse, None
            one = box.add(self.clientId, orderId, contract, order)
            one.status = status
            self._later(lambda: self._refused(one, code, text))
            return
        one = box.add(self.clientId, orderId, contract, order)
        if box.lose_reply:
            box.lose_reply = False
            self._later(self.disconnect)
            return
        self._later(lambda: self.show(one))

    def _refused(self, one: Working, code: int, text: str) -> None:
        if one.status == "Inactive":
            self.show(one)
        self.wrapper.error(one.number, code, text, "")

    @staticmethod
    def _later(work: Any) -> None:
        """As over a network: the answer comes after the call has returned."""

        asyncio.get_running_loop().call_soon(work)

    def cancelOrder(self, orderId: int, orderCancel: object = None) -> None:
        for one in self.gateway.orders:
            if (one.client, one.number) == (self.clientId, orderId):
                if one.is_open:
                    one.status = "Cancelled"
                    self._later(partial(self.show, one))
                return
        self.wrapper.error(orderId, 10147, "OrderId that needs to be cancelled is not found", "")

    def reqGlobalCancel(self, orderCancel: object = None) -> None:
        for one in self.gateway.orders:
            if one.is_open:
                one.status = "Cancelled"
                self.gateway.tell(one)

    # ---- prices ----

    def reqMarketDataType(self, marketDataType: int) -> None:
        self.gateway.price_kinds.append(marketDataType)

    def reqMktData(self, reqId: int, contract: Contract, *_: object) -> None:
        self.gateway.at_market_data(self, reqId, contract)

    def cancelMktData(self, reqId: int) -> None:
        pass
