"""Database sessions, transactions and the outbox.

An event is saved in the same transaction as the change it describes, then published. After a crash
it is published again, so handlers use `process_once` to make a repeat harmless.
"""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from psycopg import AsyncConnection
from sqlalchemy import (
    URL,
    BigInteger,
    DateTime,
    Identity,
    Index,
    MetaData,
    Select,
    String,
    Text,
    Uuid,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from quantdesk.core.bus import EventBus
from quantdesk.core.clock import Clock
from quantdesk.core.config import ConfigError, DatabaseSettings
from quantdesk.core.errors import ErrorCode, SystemProblem
from quantdesk.core.events import Event, event_from_json

_CONNECT_SECONDS = 5
_STATEMENT_MILLISECONDS = 30_000
_PUBLISHER_LOCK = 7_301_001
CHANGES = "changes"
"""The channel on which the triggers of the database announce a topic."""


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )


metadata = Base.metadata


class OutboxRow(Base):
    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    name: Mapped[str] = mapped_column(String(100))
    event: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_outbox_waiting", "id", postgresql_where=text("published_at IS NULL")),)


class ProcessedEventRow(Base):
    __tablename__ = "processed_events"

    handler: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def database_url(settings: DatabaseSettings, *, admin: bool = False) -> URL:
    """The application signs in with a limited user. Only migrations and backups use the owner."""
    password = settings.admin_password if admin else settings.password
    if password is None:
        raise ConfigError("database.admin_password is needed for this step")
    return URL.create(
        "postgresql+psycopg",
        username=settings.admin_user if admin else settings.user,
        password=password.get_secret_value(),
        host=settings.host,
        port=settings.port,
        database=settings.name,
    )


class Database:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._engine = create_async_engine(
            database_url(settings),
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "connect_timeout": _CONNECT_SECONDS,
                "options": f"-c timezone=UTC -c statement_timeout={_STATEMENT_MILLISECONDS}",
            },
        )
        self._sessions = async_sessionmaker(self._engine, expire_on_commit=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Commit at the end, or undo everything if an error leaves the block."""
        async with self._sessions.begin() as session:
            yield session

    async def changes(self, wait: float) -> AsyncIterator[frozenset[str]]:
        """The topics that any process changed, soon after it saved them.

        The first answer is empty: from then on nothing is missed. After that there is an empty answer
        whenever `wait` seconds pass without a change. A lost connection raises an error.
        """
        async with self._engine.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            await connection.execute(text(f"listen {CHANGES}"))
            pool_connection = await connection.get_raw_connection()
            driver = cast(AsyncConnection[Any], pool_connection.driver_connection)
            try:
                yield frozenset()
                while True:
                    found = frozenset(
                        [note.payload async for note in driver.notifies(timeout=wait, stop_after=1)]
                    )
                    if not found:
                        await connection.execute(text("select 1"))  # an error here means it is lost
                    yield found
            finally:
                await connection.invalidate()  # another user of this connection must not listen

    @asynccontextmanager
    async def only_one(self, name: str) -> AsyncIterator[Callable[[], Awaitable[None]]]:
        """Holds a name for as long as the block runs. Nobody else can have it at the same time.

        Gives a function that raises an error if the connection, and so the name, was lost.
        """
        query = select(func.pg_try_advisory_lock(func.hashtextextended(name, 0)))
        async with self._engine.connect() as connection:
            held = await connection.execution_options(isolation_level="AUTOCOMMIT")
            if not await held.scalar(query):
                raise SystemProblem(f"{name} is running already.", code=ErrorCode.SYSTEM_UNAVAILABLE)

            async def still_mine() -> None:
                await held.execute(text("select 1"))

            try:
                yield still_mine
            finally:
                await connection.invalidate()  # closes it, and with it the name is free again

    async def check(self) -> None:
        """Raise an error if the database does not answer."""
        async with self.transaction() as session:
            await session.execute(text("select 1"))

    async def close(self) -> None:
        await self._engine.dispose()


async def save_event(session: AsyncSession, event: Event) -> None:
    """Call this inside the transaction that makes the change."""
    session.add(OutboxRow(event_id=event.event_id, name=event.name, event=event.to_json()))
    await session.flush()


async def process_once(session: AsyncSession, handler_name: str, event: Event) -> bool:
    """True the first time. Do the work in the same transaction, so both are saved or neither is."""
    statement = (
        insert(ProcessedEventRow)
        .values(handler=handler_name, event_id=event.event_id)
        .on_conflict_do_nothing()
        .returning(ProcessedEventRow.event_id)
    )
    return (await session.execute(statement)).scalar_one_or_none() is not None


async def oldest_unpublished(session: AsyncSession) -> datetime | None:
    """When the first waiting event happened."""
    query = select(OutboxRow).where(OutboxRow.published_at.is_(None)).order_by(OutboxRow.id).limit(1)
    row = (await session.scalars(query)).one_or_none()
    return datetime.fromisoformat(json.loads(row.event)["occurred_at"]) if row else None


async def delete_old_events(
    session: AsyncSession, *, published_before: datetime, handled_before: datetime
) -> None:
    """Only finished events. One that was not published yet has no date, so it always stays."""
    await session.execute(delete(OutboxRow).where(OutboxRow.published_at < published_before))
    await session.execute(delete(ProcessedEventRow).where(ProcessedEventRow.processed_at < handled_before))


class OutboxPublisher:
    """Sends saved events in order. A database lock lets only one publisher work at a time."""

    def __init__(self, database: Database, bus: EventBus, clock: Clock) -> None:
        self._database = database
        self._bus = bus
        self._clock = clock

    async def publish_pending(self, limit: int = 100) -> int:
        """Return how many were sent. An event that fails stays first in line, and the error is raised."""
        failure: Exception | None = None
        sent = 0
        async with self._database.transaction() as session:
            if not await session.scalar(select(func.pg_try_advisory_xact_lock(_PUBLISHER_LOCK))):
                return 0
            for row in (await session.scalars(self._waiting(limit))).all():
                try:
                    await self._bus.publish(event_from_json(row.name, row.event))
                except Exception as error:  # noqa: BLE001 - raised below, after saving earlier successes
                    failure = error
                    break
                row.published_at = self._clock.now()
                sent += 1
        if failure:
            raise failure
        return sent

    @staticmethod
    def _waiting(limit: int) -> Select[OutboxRow]:
        return select(OutboxRow).where(OutboxRow.published_at.is_(None)).order_by(OutboxRow.id).limit(limit)
