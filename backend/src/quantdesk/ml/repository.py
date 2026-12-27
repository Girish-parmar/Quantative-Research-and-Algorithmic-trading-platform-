"""Runs in the database. A result is never changed or deleted."""

from datetime import datetime, timedelta
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import DateTime, Float, Index, Integer, Text, UniqueConstraint, Uuid, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, defer, mapped_column

from quantdesk.core.database import Base, Database
from quantdesk.ml.models import ModelRun, Report, RunState, Wish

GONE = timedelta(minutes=30)
"""One step of learning can take minutes. After this long without a word the worker is gone (my choice)."""
MOST_TRIES = 3
_WISH = TypeAdapter(Wish)
_REPORT = TypeAdapter(Report)


class RunRow(Base):
    __tablename__ = "model_runs"
    __table_args__ = (
        UniqueConstraint("asked_by", "request_key"),
        Index("ix_model_runs_state_asked_at", "state", "asked_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    wish: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    progress: Mapped[float] = mapped_column(Float)
    problem: Mapped[str] = mapped_column(Text)
    code_version: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str] = mapped_column(Text)
    asked_by: Mapped[UUID] = mapped_column(Uuid)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tries: Mapped[int] = mapped_column(Integer)
    report: Mapped[str | None] = mapped_column(Text)


class SavedRuns:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def add(self, item: ModelRun, key: str) -> ModelRun:
        values = {
            "id": item.id, "wish": _WISH.dump_json(item.wish).decode(), "state": item.state, "progress": 0.0,
            "problem": "", "code_version": item.code_version, "request_key": key, "asked_by": item.asked_by,
            "asked_at": item.asked_at, "tries": 0,
        }  # fmt: skip
        known = RunRow.asked_by == item.asked_by, RunRow.request_key == key
        async with self._database.transaction() as session:
            await session.execute(insert(RunRow).values(values).on_conflict_do_nothing())
            return _to_run((await session.scalars(select(RunRow).where(*known))).one())

    async def get(self, run_id: UUID) -> ModelRun | None:
        async with self._database.transaction() as session:
            row = await session.get(RunRow, run_id)
            return _to_run(row) if row else None

    async def newest(self, limit: int) -> list[ModelRun]:
        query = select(RunRow).options(defer(RunRow.report, raiseload=True))
        query = query.order_by(RunRow.asked_at.desc(), RunRow.id).limit(limit)
        async with self._database.transaction() as session:
            return [_to_run(row, with_report=False) for row in await session.scalars(query)]

    async def wishes(self) -> list[Wish]:
        async with self._database.transaction() as session:
            return [_WISH.validate_json(text) for text in await session.scalars(select(RunRow.wish))]

    async def claim(self, now: datetime, code_version: str) -> ModelRun | None:
        """Two workers never get the same one."""
        gone = (RunRow.state == RunState.RUNNING) & (RunRow.told_at < now - GONE)
        reason = f"The learning ended {MOST_TRIES} times without a result."
        async with self._database.transaction() as session:
            await session.execute(
                update(RunRow)
                .where(gone & (RunRow.tries >= MOST_TRIES))
                .values(state=RunState.FAILED, finished_at=now, problem=reason)
            )
            query = (
                select(RunRow)
                .where(or_(RunRow.state == RunState.WAITING, gone))
                .order_by(RunRow.asked_at, RunRow.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            row = await session.scalar(query)
            if row is None:
                return None
            row.state, row.told_at, row.tries = RunState.RUNNING, now, row.tries + 1
            row.progress, row.code_version = 0.0, code_version
            await session.flush()
            return _to_run(row)

    async def tell(self, run_id: UUID, progress: float, now: datetime) -> bool:
        return await self._change(run_id, [RunState.RUNNING], progress=progress, told_at=now)

    async def finish(self, run_id: UUID, now: datetime, report: Report | None, problem: str) -> None:
        """Does nothing if somebody stopped it in the last moment."""
        await self._change(
            run_id, [RunState.RUNNING], state=RunState.FAILED if report is None else RunState.DONE,
            progress=1.0, finished_at=now, problem=problem[:500],
            report=None if report is None else _REPORT.dump_json(report).decode(),
        )  # fmt: skip

    async def stop(self, run_id: UUID, now: datetime) -> bool:
        states = [RunState.WAITING, RunState.RUNNING]
        return await self._change(run_id, states, state=RunState.STOPPED, finished_at=now)

    async def _change(self, run_id: UUID, states: list[RunState], **values: object) -> bool:
        change = update(RunRow).where(RunRow.id == run_id, RunRow.state.in_(states))
        async with self._database.transaction() as session:
            done = await session.scalar(change.values(**values).returning(RunRow.id))
        return done is not None


def _to_run(row: RunRow, *, with_report: bool = True) -> ModelRun:
    report = row.report if with_report else None
    return ModelRun(
        id=row.id, wish=_WISH.validate_json(row.wish), state=RunState(row.state), progress=row.progress,
        problem=row.problem, code_version=row.code_version, asked_by=row.asked_by, asked_at=row.asked_at,
        finished_at=row.finished_at, report=None if report is None else _REPORT.validate_json(report),
    )  # fmt: skip
