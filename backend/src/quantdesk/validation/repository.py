"""Checks, attempts and final tests in the database. An attempt and a used final test are never deleted."""

import json
from collections.abc import Sequence
from datetime import date, datetime
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.backtest.repository import JobQueue, JobRow
from quantdesk.core.database import Base, Database
from quantdesk.validation.models import FinalPeriod, Trial, TrialState, Verdict, Wish

_RETURNS = TypeAdapter(dict[date, float])


class ValidationRow(JobRow):
    __tablename__ = "validations"


class SavedValidations(JobQueue[Wish, Verdict]):
    def __init__(self, database: Database) -> None:
        super().__init__(
            database, ValidationRow, TypeAdapter(Wish), TypeAdapter(Verdict),
            lambda wish: wish.setup.version_id,
        )  # fmt: skip


class TrialRow(Base):
    __tablename__ = "trials"
    __table_args__ = (UniqueConstraint("strategy_id", "fingerprint"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id"))
    version_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_versions.id"))
    fingerprint: Mapped[str] = mapped_column(Text)
    parameters: Mapped[str] = mapped_column(Text)
    first_day: Mapped[date] = mapped_column(Date)
    last_day: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(Text)
    source_id: Mapped[UUID] = mapped_column(Uuid)
    code_version: Mapped[str] = mapped_column(Text)
    begun_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(Text)
    problem: Mapped[str] = mapped_column(Text)
    trades: Mapped[int | None] = mapped_column(Integer)
    total_return: Mapped[float | None] = mapped_column(Float)
    sharpe: Mapped[float | None] = mapped_column(Float)
    returns: Mapped[str | None] = mapped_column(Text)
    data_hash: Mapped[str | None] = mapped_column(Text)


class SavedTrials:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def add(self, item: Trial) -> UUID:
        values = {
            "id": item.id, "strategy_id": item.strategy_id, "version_id": item.version_id,
            "fingerprint": item.fingerprint, "parameters": item.values, "first_day": item.start,
            "last_day": item.end, "kind": item.kind, "source_id": item.source_id,
            "code_version": item.code_version, "begun_at": item.begun_at, "state": item.state,
            "problem": item.problem,
        }  # fmt: skip
        same = TrialRow.strategy_id == item.strategy_id, TrialRow.fingerprint == item.fingerprint
        async with self._database.transaction() as session:
            await session.execute(insert(TrialRow).values(values).on_conflict_do_nothing())
            return (await session.scalars(select(TrialRow.id).where(*same))).one()

    async def end(self, item: Trial) -> None:
        returns = None if item.returns is None else _RETURNS.dump_json(dict(item.returns)).decode()
        values = {
            "state": item.state, "problem": item.problem, "trades": item.trades,
            "total_return": item.total_return, "sharpe": item.sharpe, "returns": returns,
            "data_hash": None if item.data is None else json.dumps(dict(item.data), sort_keys=True),
            "code_version": item.code_version,
        }  # fmt: skip
        change = update(TrialRow).where(TrialRow.id == item.id, TrialRow.state != TrialState.DONE)
        async with self._database.transaction() as session:
            await session.execute(change.values(**values))

    async def get(self, trial_id: UUID) -> Trial | None:
        async with self._database.transaction() as session:
            row = await session.get(TrialRow, trial_id)
            return _to_trial(row) if row else None

    async def count(self, strategy_id: UUID) -> int:
        query = select(func.count()).select_from(TrialRow).where(TrialRow.strategy_id == strategy_id)
        async with self._database.transaction() as session:
            return await session.scalar(query) or 0

    async def of(self, strategy_id: UUID) -> list[Trial]:
        query = select(TrialRow).where(TrialRow.strategy_id == strategy_id)
        async with self._database.transaction() as session:
            rows = await session.scalars(query.order_by(TrialRow.begun_at, TrialRow.id))
            return [_to_trial(row) for row in rows]


def _to_trial(row: TrialRow) -> Trial:
    return Trial(
        id=row.id, strategy_id=row.strategy_id, version_id=row.version_id, fingerprint=row.fingerprint,
        values=row.parameters, start=row.first_day, end=row.last_day, kind=row.kind, source_id=row.source_id,
        code_version=row.code_version, begun_at=row.begun_at, state=TrialState(row.state),
        problem=row.problem, trades=row.trades, total_return=row.total_return, sharpe=row.sharpe,
        returns=None if row.returns is None else _RETURNS.validate_json(row.returns),
        data=None if row.data_hash is None else json.loads(row.data_hash),
    )  # fmt: skip


class FinalPeriodRow(Base):
    """The days that are kept, and in a second line who used them. The app can only add lines."""

    __tablename__ = "holdout_locks"
    __table_args__ = (
        Index(
            "uq_holdout_locks_rules", "rules", unique=True, postgresql_where="stage = 'used'"
        ),
    )  # fmt: skip

    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id"), primary_key=True)
    stage: Mapped[str] = mapped_column(Text, primary_key=True)
    first_day: Mapped[date] = mapped_column(Date)
    last_day: Mapped[date] = mapped_column(Date)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[UUID | None] = mapped_column(ForeignKey("validations.id"))
    rules: Mapped[str] = mapped_column(Text)
    symbols: Mapped[str] = mapped_column(Text)


_KEPT, _USED = "kept", "used"


class SavedFinals:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def open(self, item: FinalPeriod) -> FinalPeriod:
        await self._insert(item, _KEPT, item.made_at, None, "", ())
        found = await self.get(item.strategy_id)
        if found is None:
            raise RuntimeError("The days of the final test were not saved.")
        return found

    async def get(self, strategy_id: UUID) -> FinalPeriod | None:
        query = select(FinalPeriodRow).where(FinalPeriodRow.strategy_id == strategy_id)
        async with self._database.transaction() as session:
            rows = {row.stage: row for row in await session.scalars(query)}
        kept, used = rows.get(_KEPT), rows.get(_USED)
        if kept is None:
            return None
        found = FinalPeriod(strategy_id, kept.first_day, kept.last_day, kept.made_at)
        if used is None:
            return found
        return FinalPeriod(
            strategy_id, kept.first_day, kept.last_day, kept.made_at, used.used_by, used.made_at
        )

    async def use(
        self, strategy_id: UUID, used_by: UUID, rules: str, symbols: Sequence[UUID], now: datetime
    ) -> bool:
        period = await self.get(strategy_id)
        if period is None:
            raise RuntimeError("This strategy has no days for a final test.")
        await self._insert(period, _USED, now, used_by, rules, symbols)
        found = await self.get(strategy_id)
        return found is not None and found.used_by == used_by

    async def used_for(self, symbols: Sequence[UUID], period: FinalPeriod) -> int:
        query = select(FinalPeriodRow.symbols).where(
            FinalPeriodRow.stage == _USED,
            FinalPeriodRow.strategy_id != period.strategy_id,
            FinalPeriodRow.first_day <= period.last_day,
            FinalPeriodRow.last_day >= period.first_day,
        )
        async with self._database.transaction() as session:
            found = [set(json.loads(text)) for text in await session.scalars(query)]
        wanted = {str(symbol) for symbol in symbols}
        return sum(bool(wanted & each) for each in found)

    async def _insert(
        self, item: FinalPeriod, stage: str, at: datetime, used_by: UUID | None, rules: str,
        symbols: Sequence[UUID],
    ) -> None:  # fmt: skip
        """Nothing happens if there is already such a line, or one of a strategy with the same rules."""
        values = {
            "strategy_id": item.strategy_id, "stage": stage, "first_day": item.first_day,
            "last_day": item.last_day, "made_at": at, "used_by": used_by, "rules": rules,
            "symbols": json.dumps([str(symbol) for symbol in symbols]),
        }  # fmt: skip
        async with self._database.transaction() as session:
            await session.execute(insert(FinalPeriodRow).values(values).on_conflict_do_nothing())
