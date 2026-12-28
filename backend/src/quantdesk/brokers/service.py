"""Connects our accounts to their brokers. Only paper accounts can be connected."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from quantdesk.access.ports import SecretStorage
from quantdesk.brokers.errors import BrokerLoginError, ConnectionSettingsError
from quantdesk.brokers.models import BrokerName, Connection, Status
from quantdesk.brokers.ports import BrokerPort
from quantdesk.brokers.repository import BrokerRepository
from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Mode
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Source
from quantdesk.instruments.ports import InstrumentReader

type Login = Mapping[str, str]
type Builder = Callable[[UUID, Login], Awaitable[BrokerPort]]
"""Makes an adapter. It raises ConnectionSettingsError if something is missing in the login."""


def label(account_id: UUID) -> str:
    """The name of the stored login."""
    return f"broker.{account_id}"


class Names:
    """Our instruments, by the names that one broker uses."""

    def __init__(self, instruments: InstrumentReader, source: Source, clock: Clock) -> None:
        self._instruments = instruments
        self._source = source
        self._clock = clock

    async def get(self, instrument_id: UUID) -> Instrument:
        return await self._instruments.get(instrument_id, self._clock.now())

    async def symbol(self, instrument_id: UUID) -> str:
        return await self._instruments.to_symbol(instrument_id, self._source, self._clock.now())

    async def find(self, symbol: str) -> Instrument | None:
        try:
            return await self._instruments.from_symbol(self._source, symbol, self._clock.now())
        except InstrumentNotFoundError:
            return None


class BrokerService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        secrets: SecretStorage,
        builders: Mapping[BrokerName, Builder],
    ) -> None:
        self._database = database
        self._clock = clock
        self._secrets = secrets
        self._builders = builders
        self._ready: dict[UUID, tuple[Connection, BrokerPort]] = {}
        self._turn = asyncio.Lock()

    async def connect(self, account_id: UUID, broker: BrokerName, login: Login, *, by: UUID) -> Connection:
        """Ask the broker first. Nothing is saved if it does not know the login."""
        builder = self._builders.get(broker)
        if builder is None:
            raise ConnectionSettingsError(f"{broker} cannot be connected yet.")
        adapter = await builder(account_id, login)
        try:
            await adapter.account(account_id)
            can = await adapter.capabilities(account_id)
        finally:
            await adapter.close()
        found = Connection(account_id, broker, Mode.PAPER, by, self._clock.now(), can.as_record())
        await self._secrets.save(label(account_id), json.dumps(dict(login)), by=by)
        try:
            async with self._database.transaction() as session:
                await BrokerRepository(session).save(found)
        except IntegrityError:
            await self._secrets.delete(label(account_id))
            raise ConnectionSettingsError(
                "This account does not exist.", code=ErrorCode.INPUT_NOT_FOUND
            ) from None
        return found

    async def connections(self) -> list[Connection]:
        async with self._database.transaction() as session:
            return await BrokerRepository(session).all()

    async def of(self, account_id: UUID) -> BrokerPort:
        """The adapter of this account. After a new login or a lockout the old one is not used again."""
        async with self._turn:
            found = await self._connection(account_id)
            ready = self._ready.get(account_id)
            if ready is not None and ready[0] == found and not found.locked:
                return ready[1]
            if ready is not None:
                del self._ready[account_id]
                await ready[1].close()
            if found.locked:
                raise BrokerLoginError(
                    "This broker connection was locked.", action="The owner must connect it again."
                )
            adapter = await self._builders[found.broker](account_id, await self.login(account_id))
            self._ready[account_id] = (found, adapter)
            return adapter

    async def login(self, account_id: UUID) -> dict[str, str]:
        """For the watchdog, which keeps its own encrypted copy."""
        found: dict[str, str] = json.loads(await self._secrets.read(label(account_id)))
        return found

    async def _connection(self, account_id: UUID) -> Connection:
        async with self._database.transaction() as session:
            found = await BrokerRepository(session).get(account_id)
        if found is None:
            raise BrokerLoginError("This account has no broker yet.", action="Connect one first.")
        return found

    async def status(self, account_id: UUID) -> Status:
        found = await self._connection(account_id)
        try:
            broker = await self.of(account_id)
            account = await broker.account(account_id)
            positions, orders = await broker.positions(account_id), await broker.open_orders(account_id)
        except AppError as error:
            return Status(found, None, (), (), error.message)
        return Status(found, account, tuple(positions), tuple(orders))

    async def lock(self, account_id: UUID) -> None:
        """No call goes to this broker any more, and the login is thrown away."""
        async with self._database.transaction() as session:
            await BrokerRepository(session).lock(account_id)
        await self._secrets.delete(label(account_id))

    async def disconnect(self, account_id: UUID) -> None:
        async with self._database.transaction() as session:
            await BrokerRepository(session).remove(account_id)
        await self._secrets.delete(label(account_id))

    async def close(self) -> None:
        for _, adapter in self._ready.values():
            await adapter.close()
        self._ready.clear()
