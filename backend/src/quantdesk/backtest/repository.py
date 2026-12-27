"""Wishes and their results in the database. A result is never changed or deleted."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, declared_attr, defer, mapped_column

from quantdesk.backtest.models import Asked, Result, Setup, State
from quantdesk.core.database import Base, Database

GONE = timedelta(minutes=10)
"""A worker tells about its progress every second. After this long without a word it is gone (my choice)."""
MOST_TRIES = 3


class JobRow(Base):
    """One line for each wish. Every kind of wish has its own table with these columns."""

    __abstract__ = True

    @declared_attr.directive
    def __table_args__(cls) -> tuple[Any, ...]:
        name = f"ix_{cls.__tablename__}_state_asked_at"
        return UniqueConstraint("asked_by", "request_key"), Index(name, "state", "asked_at")

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_versions.id"), index=True)
    setup: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    progress: Mapped[float] = mapped_column(Float)
    problem: Mapped[str] = mapped_column(Text)
    code_version: Mapped[str] = mapped_column(Text)
    limits_hash: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str] = mapped_column(Text)
    asked_by: Mapped[UUID] = mapped_column(Uuid)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tries: Mapped[int] = mapped_column(Integer)
    result: Mapped[str | None] = mapped_column(Text)


class BacktestRow(JobRow):
    __tablename__ = "backtests"


class JobQueue[W, R]:
    def __init__(
        self,
        database: Database,
        row: type[JobRow],
        setup: TypeAdapter[W],
        result: TypeAdapter[R],
        version_of: Callable[[W], UUID],
    ) -> None:
        self._database = database
        self._row = row
        self._setup = setup
        self._result = result
        self._version_of = version_of

    async def add(self, item: Asked[W, R], key: str) -> Asked[W, R]:
        values = {
            "id": item.id,
            "version_id": self._version_of(item.setup),
            "setup": self._setup.dump_json(item.setup).decode(),
            "state": item.state,
            "progress": 0.0,
            "problem": "",
            "code_version": item.code_version,
            "limits_hash": item.limits_hash,
            "request_key": key,
            "asked_by": item.asked_by,
            "asked_at": item.asked_at,
            "tries": 0,
        }
        async with self._database.transaction() as session:
            await session.execute(insert(self._row).values(values).on_conflict_do_nothing())
            known = self._row.asked_by == item.asked_by, self._row.request_key == key
            return self._to_item((await session.scalars(select(self._row).where(*known))).one())

    async def get(self, item_id: UUID) -> Asked[W, R] | None:
        async with self._database.transaction() as session:
            row = await session.get(self._row, item_id)
            return self._to_item(row) if row else None

    async def newest(self, version_id: UUID | None, limit: int) -> list[Asked[W, R]]:
        query = select(self._row).options(defer(self._row.result, raiseload=True))
        if version_id is not None:
            query = query.where(self._row.version_id == version_id)
        query = query.order_by(self._row.asked_at.desc(), self._row.id).limit(limit)
        async with self._database.transaction() as session:
            return [self._to_item(row, with_result=False) for row in await session.scalars(query)]

    async def claim(self, now: datetime, code_version: str) -> Asked[W, R] | None:
        """Two workers never get the same one. The version of the code that does the work is what counts."""
        gone = (self._row.state == State.RUNNING) & (self._row.told_at < now - GONE)
        async with self._database.transaction() as session:
            too_often = gone & (self._row.tries >= MOST_TRIES)
            reason = f"The test ended {MOST_TRIES} times without a result."
            await session.execute(
                update(self._row).where(too_often).values(state=State.FAILED, finished_at=now, problem=reason)
            )
            query = (
                select(self._row)
                .where(or_(self._row.state == State.WAITING, gone))
                .order_by(self._row.asked_at, self._row.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            row = await session.scalar(query)
            if row is None:
                return None
            row.state, row.told_at, row.tries = State.RUNNING, now, row.tries + 1
            row.progress, row.code_version = 0.0, code_version
            await session.flush()
            return self._to_item(row)

    async def tell(self, item_id: UUID, progress: float, now: datetime) -> bool:
        return await self._change(item_id, [State.RUNNING], progress=progress, told_at=now)

    async def finish(self, item_id: UUID, now: datetime, result: R | None, problem: str) -> None:
        """Does nothing if somebody stopped it in the last moment."""
        await self._change(
            item_id,
            [State.RUNNING],
            state=State.FAILED if result is None else State.DONE,
            progress=1.0,
            finished_at=now,
            problem=problem[:500],
            result=None if result is None else self._result.dump_json(result).decode(),
        )

    async def stop(self, item_id: UUID, now: datetime) -> bool:
        states = [State.WAITING, State.RUNNING]
        return await self._change(item_id, states, state=State.STOPPED, finished_at=now)

    async def _change(self, item_id: UUID, states: list[State], **values: object) -> bool:
        change = update(self._row).where(self._row.id == item_id, self._row.state.in_(states))
        async with self._database.transaction() as session:
            done = await session.scalar(change.values(**values).returning(self._row.id))
        return done is not None

    def _to_item(self, row: JobRow, *, with_result: bool = True) -> Asked[W, R]:
        saved = row.result if with_result else None
        return Asked(
            id=row.id,
            setup=self._setup.validate_json(row.setup),
            state=State(row.state),
            progress=row.progress,
            problem=row.problem,
            code_version=row.code_version,
            limits_hash=row.limits_hash,
            asked_by=row.asked_by,
            asked_at=row.asked_at,
            finished_at=row.finished_at,
            result=None if saved is None else self._result.validate_json(saved),
        )


class SavedBacktests(JobQueue[Setup, Result]):
    def __init__(self, database: Database) -> None:
        super().__init__(
            database, BacktestRow, TypeAdapter(Setup), TypeAdapter(Result), lambda setup: setup.version_id
        )
