"""The one interface that every broker adapter offers.

An adapter belongs to one account. Only `orders/router.py` may call `submit`, and only the emergency
module may call `reduce_position` and `cancel_all` without it.
"""

from collections.abc import AsyncGenerator, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantdesk.brokers.capabilities import Capabilities
from quantdesk.brokers.models import BrokerAccount, BrokerOrder, BrokerPosition, BrokerUpdate, Submission
from quantdesk.core.domain import Fill, OrderIntent
from quantdesk.instruments.models import Instrument


class Approved(Protocol):
    """An order that the risk check approved. `risk.models.ApprovedOrder` is one."""

    @property
    def decision_id(self) -> UUID: ...
    @property
    def intent(self) -> OrderIntent: ...
    @property
    def seal(self) -> bytes: ...


class InstrumentBook(Protocol):
    """Finds our instruments and the names that a broker uses for them."""

    async def get(self, instrument_id: UUID) -> Instrument: ...
    async def symbol(self, instrument_id: UUID) -> str: ...
    async def find(self, symbol: str) -> Instrument | None: ...


class BrokerPort(Protocol):
    async def capabilities(self, account_id: UUID) -> Capabilities: ...

    async def submit(self, order: Approved, client_order_id: str) -> Submission:
        """The same ID never makes a second order. An error other than a clear refusal means: ask `find`."""

    async def find(self, client_order_id: str) -> BrokerOrder | None:
        """None only if the broker clearly says that it does not have this order."""

    async def reduce_position(
        self, account_id: UUID, instrument_id: UUID, quantity: Decimal, limit: Decimal, client_order_id: str
    ) -> Submission:
        """Sell what is held, or buy back what is short. Never more than the broker's own position."""

    async def cancel(self, client_order_id: str) -> None:
        """Ask to cancel. An order that has ended already is not an error."""

    async def cancel_all(self, account_id: UUID) -> None: ...
    async def replace(self, client_order_id: str, new_limit: Decimal) -> Submission: ...
    async def open_orders(self, account_id: UUID) -> Sequence[BrokerOrder]: ...
    async def positions(self, account_id: UUID) -> Sequence[BrokerPosition]: ...
    async def account(self, account_id: UUID) -> BrokerAccount: ...

    async def fills(self, account_id: UUID, since: datetime) -> Sequence[Fill]:
        """For what was missed while the connection was lost."""

    def updates(self, account_id: UUID) -> AsyncGenerator[BrokerUpdate | None]:
        """It ends or raises an error when the connection is lost. It never reconnects by itself."""

    async def close(self) -> None: ...


class Brokers(Protocol):
    """Gives the adapter of an account."""

    async def of(self, account_id: UUID) -> BrokerPort: ...
