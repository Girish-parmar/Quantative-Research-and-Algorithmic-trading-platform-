"""Runs in the database. A result is never changed or deleted."""

import json
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    Uuid,
    or_,
    select,
    update,
)  # fmt: skip
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, defer, mapped_column
from sqlalchemy.sql.dml import ReturningUpdate

from quantdesk.core.database import Base, Database
from quantdesk.ml.model_store import ModelState, SavedModel, Shape
from quantdesk.ml.models import Method, ModelRun, Report, RunState, Wish

GONE = timedelta(minutes=30)
"""One step of learning can take minutes. After this long without a word the worker is gone (my choice)."""
MOST_TRIES = 3
_WISH = TypeAdapter(Wish)
_REPORT = TypeAdapter(Report)
_SHAPES = TypeAdapter(tuple[Shape, ...])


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


class ModelRow(Base):
    """Only the state, its reason and its time can change. The database refuses the rest."""

    __tablename__ = "models"
    __table_args__ = (UniqueConstraint("run_id"), UniqueConstraint("number"))

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    number: Mapped[int] = mapped_column(Integer, Identity(always=True))
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("model_runs.id"))
    method: Mapped[str] = mapped_column(Text)
    wish: Mapped[str] = mapped_column(Text)
    learned_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    up_share: Mapped[float] = mapped_column(Float)
    shapes: Mapped[str] = mapped_column(Text)
    data: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    code_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    numbers: Mapped[bytes] = mapped_column(LargeBinary)


_LIGHT = defer(ModelRow.numbers, raiseload=True)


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

    async def finish(
        self,
        run_id: UUID,
        now: datetime,
        report: Report | None,
        problem: str,
        made: tuple[SavedModel, bytes] | None = None,
    ) -> None:
        """Does nothing if somebody stopped it in the last moment."""
        change = _change(
            run_id, [RunState.RUNNING], state=RunState.FAILED if report is None else RunState.DONE,
            progress=1.0, finished_at=now, problem=problem[:500],
            report=None if report is None else _REPORT.dump_json(report).decode(),
        )  # fmt: skip
        async with self._database.transaction() as session:
            if await session.scalar(change) is not None and made is not None:
                session.add(_to_row(*made))

    async def stop(self, run_id: UUID, now: datetime) -> bool:
        states = [RunState.WAITING, RunState.RUNNING]
        return await self._change(run_id, states, state=RunState.STOPPED, finished_at=now)

    async def _change(self, run_id: UUID, states: list[RunState], **values: object) -> bool:
        async with self._database.transaction() as session:
            return await session.scalar(_change(run_id, states, **values)) is not None

    # ---- saved models ----

    async def models(self) -> list[SavedModel]:
        query = select(ModelRow).options(_LIGHT).order_by(ModelRow.number.desc())
        async with self._database.transaction() as session:
            return [_to_model(row) for row in await session.scalars(query)]

    async def model(self, model_id: UUID) -> SavedModel | None:
        query = select(ModelRow).options(_LIGHT).where(ModelRow.id == model_id)
        async with self._database.transaction() as session:
            row = await session.scalar(query)
            return _to_model(row) if row else None

    async def numbers(self, model_id: UUID) -> bytes:
        async with self._database.transaction() as session:
            return (await session.scalars(select(ModelRow.numbers).where(ModelRow.id == model_id))).one()

    async def leave(self, model_id: UUID, state: ModelState, reason: str, now: datetime) -> bool:
        change = (
            update(ModelRow)
            .where(ModelRow.id == model_id, ModelRow.state == ModelState.ACTIVE)
            .values(state=state, reason=reason[:500], changed_at=now)
            .returning(ModelRow.id)
        )
        async with self._database.transaction() as session:
            return await session.scalar(change) is not None


def _change(run_id: UUID, states: list[RunState], **values: object) -> ReturningUpdate[tuple[UUID]]:
    found = update(RunRow).where(RunRow.id == run_id, RunRow.state.in_(states))
    return found.values(**values).returning(RunRow.id)


def _to_row(model: SavedModel, numbers: bytes) -> "ModelRow":
    return ModelRow(
        id=model.id, run_id=model.run_id, method=model.method, wish=_WISH.dump_json(model.wish).decode(),
        learned_until=model.learned_until, up_share=model.up_share,
        shapes=_SHAPES.dump_json(model.shapes).decode(), data=json.dumps(model.data), sha256=model.sha256,
        code_version=model.code_version, created_at=model.created_at, state=model.state, reason=model.reason,
        numbers=numbers,
    )  # fmt: skip


def _to_model(row: "ModelRow") -> SavedModel:
    return SavedModel(
        row.id, row.run_id, row.number, Method(row.method), _WISH.validate_json(row.wish), row.learned_until,
        row.up_share, _SHAPES.validate_json(row.shapes), json.loads(row.data), row.sha256, row.code_version,
        row.created_at, ModelState(row.state), row.reason, row.changed_at,
    )  # fmt: skip


def _to_run(row: RunRow, *, with_report: bool = True) -> ModelRun:
    report = row.report if with_report else None
    return ModelRun(
        id=row.id, wish=_WISH.validate_json(row.wish), state=RunState(row.state), progress=row.progress,
        problem=row.problem, code_version=row.code_version, asked_by=row.asked_by, asked_at=row.asked_at,
        finished_at=row.finished_at, report=None if report is None else _REPORT.validate_json(report),
    )  # fmt: skip
