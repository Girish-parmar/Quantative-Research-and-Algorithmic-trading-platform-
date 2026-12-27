"""Saved risk decisions, and the lock that allows one decision at a time for each account."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String, Text, Uuid, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base, Database
from quantdesk.core.domain import Leg, Mode, OrderIntent, Side
from quantdesk.risk.models import Decision, Outcome, RuleResult, WorkingOrder, scaled


class RiskDecisionRow(Base):
    __tablename__ = "risk_decisions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    account_id: Mapped[UUID] = mapped_column(Uuid)
    intent_id: Mapped[UUID] = mapped_column(Uuid)
    trace_id: Mapped[str] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(10))
    units: Mapped[int] = mapped_column(Integer)
    reduces_risk: Mapped[bool] = mapped_column(Boolean)
    intent: Mapped[str] = mapped_column(Text)
    results: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(outcome = 'refuse') = (units = 0)", name="units"),
        Index("ix_risk_decisions_account_id", "account_id", "decided_at"),
        Index("ix_risk_decisions_trace_id", "trace_id"),
    )


def _intent_to_json(intent: OrderIntent) -> str:
    legs = [[str(leg.instrument_id), leg.side, str(leg.quantity), leg.opens_position] for leg in intent.legs]
    return json.dumps(
        {
            "strategy_version_id": str(intent.strategy_version_id),
            "mode": intent.mode,
            "legs": legs,
            "limit_price": None if intent.limit_price is None else str(intent.limit_price),
            "purpose": intent.purpose,
            "created_at": intent.created_at.isoformat(),
        }
    )


def _to_decision(row: RiskDecisionRow) -> Decision:
    saved = json.loads(row.intent)
    limit = saved["limit_price"]
    intent = OrderIntent(
        intent_id=row.intent_id,
        account_id=row.account_id,
        strategy_version_id=UUID(saved["strategy_version_id"]),
        mode=Mode(saved["mode"]),
        legs=tuple(
            Leg(UUID(item), Side(side), Decimal(quantity), opens)
            for item, side, quantity, opens in saved["legs"]
        ),
        limit_price=None if limit is None else Decimal(limit),
        purpose=saved["purpose"],
        created_at=datetime.fromisoformat(saved["created_at"]),
        trace_id=row.trace_id,
    )
    results = tuple(
        RuleResult(rule, Outcome(outcome), units, reason)
        for rule, outcome, units, reason in json.loads(row.results)
    )
    return Decision(
        id=row.id,
        intent=intent,
        outcome=Outcome(row.outcome),
        units=row.units,
        reduces_risk=row.reduces_risk,
        results=results,
        decided_at=row.decided_at,
        expires_at=row.expires_at,
    )


class RiskTurn:
    def __init__(self, session: AsyncSession, account_id: UUID) -> None:
        self._session = session
        self._account_id = account_id

    async def lock(self) -> None:
        key = func.hashtextextended(f"risk/{self._account_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def approvals(self, now: datetime) -> list[WorkingOrder]:
        """Orders that were approved and may be sent any moment. The newest answer of each one counts."""
        query = (
            select(RiskDecisionRow)
            .where(RiskDecisionRow.account_id == self._account_id, RiskDecisionRow.expires_at > now)
            .order_by(RiskDecisionRow.decided_at)
        )
        newest = {row.intent_id: _to_decision(row) for row in await self._session.scalars(query)}
        return [_promised(found) for found in newest.values() if found.units]

    async def save(self, decision: Decision) -> None:
        intent = decision.intent
        results = [[item.rule, item.outcome, item.units, item.reason] for item in decision.results]
        self._session.add(
            RiskDecisionRow(
                id=decision.id,
                account_id=intent.account_id,
                intent_id=intent.intent_id,
                trace_id=intent.trace_id,
                outcome=decision.outcome,
                units=decision.units,
                reduces_risk=decision.reduces_risk,
                intent=_intent_to_json(intent),
                results=json.dumps(results),
                decided_at=decision.decided_at,
                expires_at=decision.expires_at,
            )
        )
        await self._session.flush()


class SavedDecisions:
    def __init__(self, database: Database) -> None:
        self._database = database

    @asynccontextmanager
    async def turn(self, account_id: UUID) -> AsyncIterator[RiskTurn]:
        async with self._database.transaction() as session:
            turn = RiskTurn(session, account_id)
            await turn.lock()
            yield turn

    async def get(self, decision_id: UUID) -> Decision | None:
        async with self._database.transaction() as session:
            row = await session.get(RiskDecisionRow, decision_id)
            return _to_decision(row) if row else None

    async def newest(self, account_id: UUID | None, limit: int) -> list[Decision]:
        query = select(RiskDecisionRow).order_by(RiskDecisionRow.decided_at.desc()).limit(limit)
        if account_id is not None:
            query = query.where(RiskDecisionRow.account_id == account_id)
        async with self._database.transaction() as session:
            return [_to_decision(row) for row in await session.scalars(query)]


class DecisionsInMemory:
    """For a backtest. Only one order is decided at a time there, so nothing has to be locked."""

    def __init__(self) -> None:
        self._decisions: dict[UUID, Decision] = {}
        self._recent: list[Decision] = []

    @asynccontextmanager
    async def turn(self, account_id: UUID) -> AsyncIterator["DecisionsInMemory"]:
        yield self

    async def approvals(self, now: datetime) -> list[WorkingOrder]:
        self._recent = [item for item in self._recent if item.expires_at > now]
        newest = {item.intent.intent_id: item for item in self._recent}
        return [_promised(item) for item in newest.values() if item.units]

    async def save(self, decision: Decision) -> None:
        self._decisions[decision.id] = decision
        self._recent.append(decision)

    async def get(self, decision_id: UUID) -> Decision | None:
        return self._decisions.get(decision_id)

    async def newest(self, account_id: UUID | None, limit: int) -> list[Decision]:
        return list(self._decisions.values())[::-1][:limit]


def _promised(found: Decision) -> WorkingOrder:
    return WorkingOrder(
        found.intent.intent_id,
        found.intent.strategy_version_id,
        scaled(found.intent, found.units).legs,
        found.intent.limit_price,
        sent=False,
    )
