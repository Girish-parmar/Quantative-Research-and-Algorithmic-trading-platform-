"""Decides about orders. No other code may approve one."""

import hashlib
import hmac
import logging
import secrets
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from quantdesk.core.clock import Clock
from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import OrderIntent
from quantdesk.core.errors import ErrorCode
from quantdesk.risk.errors import RiskRefusedError, UnknownValueError
from quantdesk.risk.models import (
    ApprovedOrder,
    Case,
    Decision,
    Outcome,
    RiskSnapshot,
    RuleResult,
    scaled,
    units_of,
)
from quantdesk.risk.ports import DecisionBook, RestrictionReader, RiskRule, SnapshotReader
from quantdesk.risk.rules import loss_rules, order_rules, portfolio_rules

_LOGGER = logging.getLogger(__name__)
_LIFETIME = timedelta(seconds=5)
_ROUNDS = 10


def always(order: OrderLimits, limits: RiskLimits) -> tuple[RiskRule, ...]:
    """These also hold for an order that only reduces risk."""
    return (
        order_rules.ModeRule(limits),
        order_rules.PositionRule(),
        order_rules.DuplicateRule(),
        order_rules.PriceRule(order),
    )


def for_new_risk(order: OrderLimits, limits: RiskLimits) -> tuple[RiskRule, ...]:
    return (
        loss_rules.BlockedRule(),
        order_rules.EligibilityRule(limits),
        order_rules.RestrictionRule(),
        order_rules.FreshPricesRule(order),
        order_rules.SpreadRule(order),
        loss_rules.DailyLossRule(limits.loss),
        loss_rules.DrawdownRule(limits.loss),
        loss_rules.OrderRateRule(limits.loss),
        loss_rules.EntryCountRule(limits.loss),
        order_rules.OrderValueRule(order),
        order_rules.LossPerTradeRule(order),
        order_rules.VolumeRule(order),
        portfolio_rules.CashRule(),
        portfolio_rules.PositionLimitRule(limits.portfolio),
        portfolio_rules.ExposureRule(limits.portfolio),
        portfolio_rules.MarginRule(limits.portfolio),
        portfolio_rules.MoveRule(limits.portfolio),
        portfolio_rules.UndefinedRiskRule(limits.portfolio),
    )


def _failed(rule: str, error: Exception) -> RuleResult:
    """A rule that cannot answer refuses. What is unexpected also goes to the log."""
    if isinstance(error, UnknownValueError):
        return RuleResult(rule, Outcome.REFUSE, 0, str(error))
    message = "%s: the check %s failed, so the order is refused."
    _LOGGER.error(message, ErrorCode.RISK_RULE_FAILED, rule, exc_info=error)
    return RuleResult(rule, Outcome.REFUSE, 0, "The check itself failed.")


class RiskEngine:
    """The rules alone, without a database. The same order and snapshot always give the same answer."""

    def __init__(
        self,
        order: OrderLimits,
        limits: RiskLimits,
        *,
        always_on: Sequence[RiskRule] | None = None,
        new_risk: Sequence[RiskRule] | None = None,
    ) -> None:
        self.always = tuple(always_on if always_on is not None else always(order, limits))
        self.new_risk = tuple(new_risk if new_risk is not None else for_new_risk(order, limits))

    def judge(self, intent: OrderIntent, snapshot: RiskSnapshot) -> tuple[int, bool, tuple[RuleResult, ...]]:
        """The approved units, whether the order only reduces risk, and what every rule said."""
        try:
            units = units_of(intent.legs)
        except UnknownValueError as error:
            return 0, False, (_failed("quantity", error),)
        answers = self._run(self.always, intent, snapshot, units)
        units = _smallest(answers, units)
        reduces = bool(units) and self._reduces(scaled(intent, units), snapshot)
        rules = self.always if reduces else self.always + self.new_risk
        if not reduces:
            answers += self._run(self.new_risk, intent, snapshot, units_of(intent.legs))
        units = _smallest(answers, units)
        return self._settle(rules, intent, snapshot, units), reduces, answers

    def _settle(
        self,
        rules: tuple[RiskRule, ...],
        intent: OrderIntent,
        snapshot: RiskSnapshot,
        units: int,
    ) -> int:
        """A smaller size must pass every rule again: a hedge that was made smaller protects less."""
        if units == units_of(intent.legs) or not units:
            return units
        for _ in range(_ROUNDS):
            again = self._run(rules, scaled(intent, units), snapshot, units)
            smaller = _smallest(again, units)
            if smaller == units:
                return units
            if not smaller:
                return 0
            units = smaller
        return 0

    def _reduces(self, intent: OrderIntent, snapshot: RiskSnapshot) -> bool:
        try:
            return Case(intent, snapshot).reduces_risk()
        except UnknownValueError:
            return False

    def _run(
        self, rules: tuple[RiskRule, ...], intent: OrderIntent, snapshot: RiskSnapshot, units: int
    ) -> tuple[RuleResult, ...]:
        return tuple(self._ask(rule, intent, snapshot, units) for rule in rules)

    def _ask(self, rule: RiskRule, intent: OrderIntent, snapshot: RiskSnapshot, units: int) -> RuleResult:
        try:
            result = rule.check(intent, snapshot)
        except Exception as error:  # noqa: BLE001 - whatever went wrong, the order is refused
            return _failed(rule.name, error)
        if 0 <= result.units <= units:
            return result
        return _failed(rule.name, ValueError("a rule may only keep or reduce the size"))


def _smallest(answers: Sequence[RuleResult], units: int) -> int:
    return min([units, *(0 if a.outcome is Outcome.REFUSE else a.units for a in answers)])


class RiskService:
    def __init__(
        self,
        engine: RiskEngine,
        book: DecisionBook,
        restrictions: RestrictionReader,
        clock: Clock,
    ) -> None:
        self._engine = engine
        self._book = book
        self._restrictions = restrictions
        self._clock = clock
        self._key = secrets.token_bytes(32)

    async def decide(
        self, intent: OrderIntent, reader: SnapshotReader
    ) -> tuple[Decision, ApprovedOrder | None]:
        """Read, judge and save while the account is locked, so two orders cannot use the same cash."""
        async with self._book.turn(intent.account_id) as turn:
            now = self._clock.now()
            results: tuple[RuleResult, ...]
            try:
                snapshot = await self._snapshot(intent, reader, now)
            except Exception as error:  # noqa: BLE001 - without a snapshot nothing is approved
                units, reduces, results = 0, False, (_failed("snapshot", error),)
            else:
                waiting = {order.intent_id for order in snapshot.working}
                promised = [o for o in await turn.approvals(now) if o.intent_id not in waiting]
                snapshot = replace(snapshot, working=(*snapshot.working, *promised))
                units, reduces, results = self._engine.judge(intent, snapshot)
            decision = _decision(intent, units, reduces, results, now)
            await turn.save(decision)
        if not units:
            return decision, None
        order = ApprovedOrder(decision.id, scaled(intent, units), units, decision.expires_at, b"")
        return decision, replace(order, seal=self._seal(order))

    async def _snapshot(self, intent: OrderIntent, reader: SnapshotReader, now: datetime) -> RiskSnapshot:
        snapshot = await reader.read(intent, now)
        found = {}
        for leg in intent.legs:
            events = await self._restrictions.restrictions(leg.instrument_id, as_of=now)
            found[leg.instrument_id] = frozenset(event.kind for event in events)
        return replace(snapshot, as_of=now, restrictions=found)

    async def confirm(self, order: ApprovedOrder) -> None:
        """The router asks this just before it sends. Anything unusual means no."""
        if not hmac.compare_digest(order.seal, self._seal(order)):
            raise RiskRefusedError("This order was not approved by the risk check.")
        if self._clock.now() >= order.expires_at:
            raise RiskRefusedError("The approval of this order is too old. It needs a new risk check.")
        decision = await self._book.get(order.decision_id)
        if decision is None or not decision.units or decision.units != order.units:
            raise RiskRefusedError("The saved risk decision does not allow this order.")

    def _seal(self, order: ApprovedOrder) -> bytes:
        content = repr((order.decision_id, order.intent, order.units, order.expires_at))
        return hmac.new(self._key, content.encode(), hashlib.sha256).digest()

    async def newest(self, account_id: UUID | None = None, limit: int = 100) -> list[Decision]:
        return await self._book.newest(account_id, limit)


def _decision(
    intent: OrderIntent, units: int, reduces: bool, results: tuple[RuleResult, ...], now: datetime
) -> Decision:
    outcome = Outcome.REFUSE if not units else Outcome.ALLOW
    if units and units < units_of(intent.legs):
        outcome = Outcome.SHRINK
    return Decision(uuid4(), intent, outcome, units, reduces, results, now, now + _LIFETIME)
