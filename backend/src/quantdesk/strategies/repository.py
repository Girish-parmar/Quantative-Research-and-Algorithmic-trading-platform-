"""Saved versions, states and steps. The application may add and read them, never change them."""

import json
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, time
from decimal import Decimal
from hashlib import sha256
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    Select,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base, Database
from quantdesk.core.domain import Side
from quantdesk.core.ids import new_id
from quantdesk.scanner.conditions import Checked
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.evaluator import day_in_new_york
from quantdesk.strategies.lifecycle import State, StateChange
from quantdesk.strategies.models import Action, ChosenContract, Fired, Past, Run, Step, StepKind, Version
from quantdesk.strategies.schema import Document, read

_NEW_YORK = ZoneInfo("America/New_York")


class StrategyRow(Base):
    __tablename__ = "strategies"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)


class VersionRow(Base):
    __tablename__ = "strategy_versions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    strategy_id: Mapped[UUID] = mapped_column(ForeignKey("strategies.id"))
    number: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    instrument_ids: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("strategy_id", "number"),)


class StateRow(Base):
    __tablename__ = "strategy_states"

    version_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_versions.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    state: Mapped[str] = mapped_column(String(20))
    changed_by: Mapped[UUID] = mapped_column(Uuid)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(500))
    evidence_id: Mapped[UUID | None] = mapped_column(Uuid)


class ActionRow(Base):
    __tablename__ = "strategy_actions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("strategy_versions.id"))
    account_id: Mapped[UUID] = mapped_column(Uuid)
    mode: Mapped[str] = mapped_column(String(10))
    step_key: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    set_id: Mapped[str] = mapped_column(String(40))
    instrument_id: Mapped[UUID] = mapped_column(Uuid)
    entry_id: Mapped[UUID | None] = mapped_column(Uuid)
    adjustment_id: Mapped[str] = mapped_column(String(40))
    number: Mapped[int] = mapped_column(Integer)
    bar_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    details: Mapped[str] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("version_id", "account_id", "mode", "step_key"),)


def fingerprint(content: str, instrument_ids: str) -> str:
    return sha256(f"{content}\n{instrument_ids}".encode()).hexdigest()


class StrategyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock(self, name: str) -> None:
        key = func.hashtextextended(f"strategies/{name}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def add(
        self, document: Document, instrument_ids: Sequence[UUID], by: UUID, at: datetime
    ) -> tuple[UUID, bool]:
        """The ID of the new version, or of the newest one if nothing changed."""
        await self.lock(document.name)
        strategy = await self._session.scalar(select(StrategyRow).where(StrategyRow.name == document.name))
        if strategy is None:
            strategy = StrategyRow(id=new_id(), name=document.name)
            self._session.add(strategy)
            await self._session.flush()
        newest = await self._session.scalar(
            select(VersionRow)
            .where(VersionRow.strategy_id == strategy.id)
            .order_by(VersionRow.number.desc())
            .limit(1)
        )
        content, ids = document.to_text(), json.dumps([str(item) for item in instrument_ids])
        content_hash = fingerprint(content, ids)
        if newest is not None and newest.content_hash == content_hash:
            return newest.id, False
        row = VersionRow(
            id=new_id(),
            strategy_id=strategy.id,
            number=newest.number + 1 if newest else 1,
            content=content,
            instrument_ids=ids,
            content_hash=content_hash,
            created_by=by,
            created_at=at,
        )
        self._session.add(row)
        await self._session.flush()
        await self.add_state(StateChange(row.id, 1, State.DRAFT, by, at, "new version", None))
        return row.id, True

    async def add_state(self, change: StateChange) -> None:
        self._session.add(
            StateRow(
                version_id=change.version_id,
                number=change.number,
                state=change.state,
                changed_by=change.changed_by,
                changed_at=change.changed_at,
                reason=change.reason,
                evidence_id=change.evidence_id,
            )
        )
        await self._session.flush()

    async def states(self, version_id: UUID) -> list[StateChange]:
        query = select(StateRow).where(StateRow.version_id == version_id).order_by(StateRow.number)
        return [
            StateChange(
                row.version_id,
                row.number,
                State(row.state),
                row.changed_by,
                row.changed_at,
                row.reason,
                row.evidence_id,
            )
            for row in await self._session.scalars(query)
        ]

    async def get(self, version_id: UUID) -> Version | None:
        row = await self._session.get(VersionRow, version_id)
        return (await self._versions([row]))[0] if row else None

    async def newest(self) -> list[Version]:
        """The newest version of each strategy, by name."""
        query = (
            select(VersionRow)
            .ext(distinct_on(StrategyRow.name))
            .join(StrategyRow)
            .order_by(StrategyRow.name, VersionRow.number.desc())
        )
        return await self._versions(list(await self._session.scalars(query)))

    async def versions_of(self, strategy_id: UUID) -> list[Version]:
        query = select(VersionRow).where(VersionRow.strategy_id == strategy_id).order_by(VersionRow.number)
        return await self._versions(list(await self._session.scalars(query)))

    async def _versions(self, rows: Sequence[VersionRow]) -> list[Version]:
        query = (
            select(StateRow.version_id, StateRow.state)
            .ext(distinct_on(StateRow.version_id))
            .where(StateRow.version_id.in_([row.id for row in rows]))
            .order_by(StateRow.version_id, StateRow.number.desc())
        )
        states = {version_id: state for version_id, state in await self._session.execute(query)}
        return [_to_version(row, State(states[row.id])) for row in rows]


def _to_version(row: VersionRow, state: State) -> Version:
    if fingerprint(row.content, row.instrument_ids) != row.content_hash:
        raise StrategyError("A saved strategy was changed outside the application, so it is not used.")
    return Version(
        id=row.id,
        strategy_id=row.strategy_id,
        number=row.number,
        document=read(json.loads(row.content)),
        content_hash=row.content_hash,
        instrument_ids=tuple(UUID(item) for item in json.loads(row.instrument_ids)),
        created_by=row.created_by,
        created_at=row.created_at,
        state=state,
    )


class SavedActions:
    """Steps in the database. The unique key makes sure that each one is there only once."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def past(self, run: Run, as_of: datetime) -> Past:
        rows = await self._rows(run)
        bars, adjustments, exits = set(), {}, Counter[UUID]()
        for row in rows:
            if row.entry_id is None:
                bars.add((row.set_id, row.instrument_id, row.bar_time))
            elif row.kind == StepKind.ADJUSTMENT:
                adjustments[row.entry_id, row.adjustment_id] = Fired(row.number, row.at)
            else:
                exits[row.entry_id] += 1
        return Past(_entries_on_day(rows, as_of), frozenset(bars), adjustments, dict(exits))

    async def _rows(self, run: Run) -> list[ActionRow]:
        async with self._database.transaction() as session:
            return list(await session.scalars(_of(run).order_by(ActionRow.at, ActionRow.number)))

    async def all(self, run: Run) -> list[Action]:
        """Every saved step. After a restart the engine compares them with its orders."""
        return [_to_action(row) for row in await self._rows(run)]

    async def add(
        self, run: Run, step: Step, contracts: tuple[ChosenContract, ...], at: datetime, max_entries: int
    ) -> Action | None:
        async with self._database.transaction() as session:
            key = func.hashtextextended(f"actions/{run.version_id}/{run.account_id}/{run.mode}", 0)
            await session.execute(select(func.pg_advisory_xact_lock(key)))
            if step.kind is StepKind.ENTRY:
                start = datetime.combine(day_in_new_york(at), time(), _NEW_YORK)
                rows = list(await session.scalars(_of(run).where(ActionRow.at >= start)))
                if _entries_on_day(rows, at) >= max_entries:
                    return None
            values = {
                "id": new_id(),
                "version_id": run.version_id,
                "account_id": run.account_id,
                "mode": run.mode,
                "step_key": step.key,
                "kind": step.kind,
                "set_id": step.set_id,
                "instrument_id": step.instrument_id,
                "entry_id": step.entry_id,
                "adjustment_id": step.adjustment_id,
                "number": step.number,
                "bar_time": step.bar_time,
                "at": at,
                "details": _details(step, contracts),
            }
            new = insert(ActionRow).values(values).on_conflict_do_nothing().returning(ActionRow)
            row = await session.scalar(new)
            return _to_action(row) if row else None


def _of(run: Run) -> Select[ActionRow]:
    return select(ActionRow).where(
        ActionRow.version_id == run.version_id,
        ActionRow.account_id == run.account_id,
        ActionRow.mode == run.mode,
    )


def _entries_on_day(rows: Sequence[ActionRow], as_of: datetime) -> int:
    today = day_in_new_york(as_of)
    return sum(row.kind == StepKind.ENTRY and day_in_new_york(row.at) == today for row in rows)


def _details(step: Step, contracts: tuple[ChosenContract, ...]) -> str:
    return json.dumps(
        {
            "reason": step.reason,
            "checks": [[c.text, c.left, c.right, c.met] for c in step.checks],
            "contracts": [
                [str(c.instrument_id), c.side, c.ratio, str(c.bid), str(c.ask), str(c.delta)]
                for c in contracts
            ],
        }
    )


def _to_action(row: ActionRow) -> Action:
    details = json.loads(row.details)
    step = Step(
        kind=StepKind(row.kind),
        set_id=row.set_id,
        instrument_id=row.instrument_id,
        entry_id=row.entry_id,
        adjustment_id=row.adjustment_id,
        reason=details["reason"],
        checks=tuple(Checked(*item) for item in details["checks"]),
        bar_time=row.bar_time,
        number=row.number,
    )
    contracts = tuple(
        ChosenContract(UUID(item), Side(side), ratio, Decimal(bid), Decimal(ask), Decimal(delta))
        for item, side, ratio, bid, ask, delta in details["contracts"]
    )
    return Action(row.id, step, row.at, contracts)
