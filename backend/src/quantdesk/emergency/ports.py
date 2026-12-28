"""What the emergency module needs from others."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.brokers.ports import BrokerPort
from quantdesk.emergency.models import Event, Known, Level, Local, Standing

type Reach = Callable[[Known], Awaitable[BrokerPort]]
"""Makes a connection to the broker that belongs to the watchdog alone."""


class Disk(Protocol):
    """One small file for each account. The command line writes it too, so each change is one step."""

    def accounts(self) -> Sequence[UUID]:
        """Also those that are locked out now."""

    def read(self, account_id: UUID) -> Local: ...
    def change(self, account_id: UUID, edit: Callable[[Local], Local]) -> Local: ...


class Central(Protocol):
    """The database side. Every call may fail or hang while the database is down."""

    async def known(self) -> Sequence[Known]:
        """Every account with a broker that is not locked."""

    async def standings(self) -> Mapping[UUID, Standing]: ...
    async def beats(self) -> Mapping[UUID, datetime]:
        """The last sign of life of each trading process."""

    async def save(self, event: Event) -> None:
        """The same event is saved once."""

    async def lock(self, account_id: UUID) -> None: ...


class Memory(Protocol):
    """The last known accounts, encrypted on the disk."""

    def load(self) -> Sequence[Known]: ...
    def keep(self, known: Sequence[Known]) -> None: ...
    def forget(self, account_id: UUID) -> None: ...


class Alarm(Protocol):
    async def tell(self, code: str, title: str, text: str) -> None:
        """It must also work without the database."""


class Market(Protocol):
    def is_open(self, now: datetime) -> bool: ...


class Records(Protocol):
    """What must be right before an account may go back to normal."""

    async def agree_since(self, account_id: UUID, since: datetime) -> bool: ...
    async def is_connected(self, account_id: UUID) -> bool: ...


class LevelReader(Protocol):
    async def level(self, account_id: UUID) -> Level: ...
