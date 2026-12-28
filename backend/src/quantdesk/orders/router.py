"""The only code that sends an order to a broker."""

import logging
from dataclasses import replace

from quantdesk.brokers.ports import Brokers
from quantdesk.core.clock import Clock
from quantdesk.core.domain import OrderState, Purpose
from quantdesk.core.errors import BrokerError, OrderError
from quantdesk.core.retry import submit_once
from quantdesk.orders.errors import DuplicateOrderError
from quantdesk.orders.lifecycle import move
from quantdesk.orders.models import SavedOrder
from quantdesk.orders.ports import OrderStore
from quantdesk.risk.errors import RiskRefusedError
from quantdesk.risk.models import ApprovedOrder
from quantdesk.risk.ports import RiskGate

_LOGGER = logging.getLogger(__name__)
_SECONDS = 10
_READY = {OrderState.APPROVED, OrderState.WAITING_FOR_OWNER}
_ADDS_RISK = {Purpose.ENTRY, Purpose.ADJUSTMENT}


class OrderRouter:
    def __init__(self, store: OrderStore, brokers: Brokers, risk: RiskGate, clock: Clock) -> None:
        self._store = store
        self._brokers = brokers
        self._risk = risk
        self._clock = clock

    async def send(self, order: SavedOrder, approved: ApprovedOrder) -> SavedOrder:
        """Send it once. After an unclear answer it is never sent again: the broker is asked about it."""
        intent = approved.intent
        if intent != order.intent:
            raise RiskRefusedError("The approval belongs to another order.")
        if intent.purpose in _ADDS_RISK:
            waiting = await self._store.open(intent.account_id)
            if any(
                o.state in {OrderState.UNKNOWN, OrderState.SUBMITTING} for o in waiting if o.id != order.id
            ):
                raise RiskRefusedError("The state of an earlier order is not known yet.")
        broker = await self._brokers.of(intent.account_id)
        await self._risk.confirm(approved)

        def start(now: SavedOrder, _: object) -> SavedOrder:
            if now.state not in _READY or now.cancel_asked:
                raise DuplicateOrderError("This order was sent or stopped already.")
            moment = self._clock.now()
            return replace(move(now, OrderState.SUBMITTING, moment), sent_at=moment)

        # Saved before it is sent. If the process stops here, the broker is asked before anything else.
        await self._store.change(order.id, start)
        try:
            done = await submit_once(lambda: broker.submit(approved, order.id), timeout=_SECONDS)
        except OrderError:
            _LOGGER.exception("order.unknown")
            return await self._after(order.id, OrderState.UNKNOWN, "The broker did not confirm the order.")
        except BrokerError as error:
            return await self._after(order.id, OrderState.REJECTED, error.message)
        return await self._after(order.id, OrderState.ACCEPTED, broker_order_id=done.broker_order_id)

    async def _after(
        self, client_order_id: str, state: OrderState, reason: str = "", broker_order_id: str = ""
    ) -> SavedOrder:
        def finish(now: SavedOrder, _: object) -> SavedOrder:
            if now.state is not OrderState.SUBMITTING:  # a message of the broker was faster
                return replace(now, broker_order_id=now.broker_order_id or broker_order_id)
            return replace(move(now, state, self._clock.now(), reason), broker_order_id=broker_order_id)

        return await self._store.change(client_order_id, finish)
