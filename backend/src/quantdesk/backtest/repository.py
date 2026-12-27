"""Tests and their results in the database. A result is never changed or deleted."""

from datetime import datetime, timedelta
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
from sqlalchemy.orm import Mapped, defer, mapped_column

from quantdesk.backtest.models import Backtest, Result, Setup, State
from quantdesk.core.database import Base, Database

GONE = timedelta(minutes=10)
"""A worker tells about its progress every second. After this long without a word it is gone (my choice)."""
MOST_TRIES = 3
_SETUP, _RESULT = TypeAdapter(Setup), TypeAdapter(Result)


class BacktestRow(Base):
    __tablename__ = "backtests"
    __table_args__ = (
        UniqueConstraint("asked_by", "request_key"),
        Index("ix_backtests_state_asked_at", "state", "asked_at"),
    )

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


class SavedBacktests:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def add(self, item: Backtest, key: str) -> Backtest:
        values = {
            "id": item.id,
            "version_id": item.setup.version_id,
            "setup": _SETUP.dump_json(item.setup).decode(),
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
            await session.execute(insert(BacktestRow).values(values).on_conflict_do_nothing())
            known = BacktestRow.asked_by == item.asked_by, BacktestRow.request_key == key
            return _to_backtest((await session.scalars(select(BacktestRow).where(*known))).one())

    async def get(self, backtest_id: UUID) -> Backtest | None:
        async with self._database.transaction() as session:
            row = await session.get(BacktestRow, backtest_id)
            return _to_backtest(row) if row else None

    async def newest(self, version_id: UUID | None, limit: int) -> list[Backtest]:
        query = select(BacktestRow).options(defer(BacktestRow.result, raiseload=True))
        if version_id is not None:
            query = query.where(BacktestRow.version_id == version_id)
        query = query.order_by(BacktestRow.asked_at.desc(), BacktestRow.id).limit(limit)
        async with self._database.transaction() as session:
            return [_to_backtest(row, with_result=False) for row in await session.scalars(query)]

    async def claim(self, now: datetime, code_version: str) -> Backtest | None:
        """Two workers never get the same one. The version of the code that does the work is what counts."""
        gone = (BacktestRow.state == State.RUNNING) & (BacktestRow.told_at < now - GONE)
        async with self._database.transaction() as session:
            too_often = gone & (BacktestRow.tries >= MOST_TRIES)
            reason = f"The test ended {MOST_TRIES} times without a result."
            await session.execute(
                update(BacktestRow)
                .where(too_often)
                .values(state=State.FAILED, finished_at=now, problem=reason)
            )
            query = (
                select(BacktestRow)
                .where(or_(BacktestRow.state == State.WAITING, gone))
                .order_by(BacktestRow.asked_at, BacktestRow.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            row = await session.scalar(query)
            if row is None:
                return None
            row.state, row.told_at, row.tries = State.RUNNING, now, row.tries + 1
            row.progress, row.code_version = 0.0, code_version
            await session.flush()
            return _to_backtest(row)

    async def tell(self, backtest_id: UUID, progress: float, now: datetime) -> bool:
        return await self._change(backtest_id, [State.RUNNING], progress=progress, told_at=now)

    async def finish(self, backtest_id: UUID, now: datetime, result: Result | None, problem: str) -> None:
        """Does nothing if somebody stopped it in the last moment."""
        await self._change(
            backtest_id,
            [State.RUNNING],
            state=State.FAILED if result is None else State.DONE,
            progress=1.0,
            finished_at=now,
            problem=problem[:500],
            result=None if result is None else _RESULT.dump_json(result).decode(),
        )

    async def stop(self, backtest_id: UUID, now: datetime) -> bool:
        states = [State.WAITING, State.RUNNING]
        return await self._change(backtest_id, states, state=State.STOPPED, finished_at=now)

    async def _change(self, backtest_id: UUID, states: list[State], **values: object) -> bool:
        change = update(BacktestRow).where(BacktestRow.id == backtest_id, BacktestRow.state.in_(states))
        async with self._database.transaction() as session:
            done = await session.scalar(change.values(**values).returning(BacktestRow.id))
        return done is not None


def _to_backtest(row: BacktestRow, *, with_result: bool = True) -> Backtest:
    saved = row.result if with_result else None
    return Backtest(
        id=row.id,
        setup=_SETUP.validate_json(row.setup),
        state=State(row.state),
        progress=row.progress,
        problem=row.problem,
        code_version=row.code_version,
        limits_hash=row.limits_hash,
        asked_by=row.asked_by,
        asked_at=row.asked_at,
        finished_at=row.finished_at,
        result=None if saved is None else _RESULT.validate_json(saved),
    )
