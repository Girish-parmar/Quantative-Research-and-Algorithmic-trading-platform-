"""Decides if a result can be trusted.

First all pass marks on prices that research may use. Then, once, a final test on prices that nobody has seen.
"""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from math import sqrt
from statistics import fmean, stdev
from uuid import UUID

from quantdesk.backtest.models import Kind, Result, Setup, State, in_new_york
from quantdesk.backtest.ports import Guard, Store, Tell
from quantdesk.backtest.service import do_next
from quantdesk.core.clock import Clock
from quantdesk.core.config import ValidationMarks
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.validation.errors import ValidationError
from quantdesk.validation.gates import Evidence, Gate, judge, judge_final
from quantdesk.validation.holdout import FinalTests
from quantdesk.validation.models import (
    Beside,
    CostLine,
    FinalPeriod,
    Purpose,
    Subject,
    Trial,
    Validation,
    Verdict,
    Wish,
)
from quantdesk.validation.ports import Subjects, Tester
from quantdesk.validation.statistics import deflated, outcomes, overfitting, table_of
from quantdesk.validation.trials import TrialBook, known, returns_of

_COSTS = tuple(map(Decimal, (0, 1, 2, 3)))
_ONE = Decimal(1)


def marks_hash(marks: ValidationMarks) -> str:
    return hashlib.sha256(marks.model_dump_json().encode()).hexdigest()


def t_statistic(result: Result) -> float | None:
    """The average closed trade in standard errors away from zero."""
    found = [float(line.result) for line in result.lines if line.result is not None]
    spread = stdev(found) if len(found) > 1 else 0.0
    return fmean(found) / (spread / sqrt(len(found))) if spread > 0 else None


@dataclass(frozen=True, slots=True)
class Runs:
    main: Result
    costs: Mapping[Decimal, Result]
    """The same test at other costs."""
    beside: tuple[Beside, ...]
    trials: Sequence[Trial]
    """All attempts with this strategy, with those of this check."""


def assess(runs: Runs, marks: ValidationMarks, values: str) -> Verdict:
    main, returns = runs.main, returns_of(runs.main)
    line, days = list(returns.values()), list(returns)
    sharpes, lines = known(runs.trials)
    luck = overfitting(table_of(lines, days))
    earns = [item.total_return is not None and item.total_return > 0 for item in runs.beside]
    costly = runs.costs[marks.profitable_at_cost_multiple]
    fall = main.metrics.drawdown
    gates = judge(
        Evidence(
            closed_trades=main.trades.trades,
            t_statistic=t_statistic(main),
            deflated=deflated(line, len(runs.trials), sharpes),
            overfitting=luck.probability if luck else None,
            return_at_higher_costs=costly.metrics.total_return,
            profitable_neighbours=sum(earns) / len(earns) if earns else None,
            drawdown=fall.largest if fall else None,
            sharpe=main.metrics.sharpe,
            benchmark_sharpe=main.benchmark.sharpe,
        ),
        marks,
    )
    notes = list(main.notes)
    if not earns:
        notes.append("No parameter is a number, so nothing shows whether a small change ruins the result.")
    found = _verdict(main, gates, marks, values, len(runs.trials), notes)
    costs = sorted({**runs.costs, _ONE: main}.items())
    return replace(
        found,
        costs=tuple(CostLine(each, one.metrics.total_return, one.metrics.sharpe) for each, one in costs),
        beside=runs.beside,
        overfitting=luck,
    )


def _verdict(
    main: Result, gates: tuple[Gate, ...], marks: ValidationMarks, values: str, trials: int, notes: list[str]
) -> Verdict:
    return Verdict(
        passed=all(gate.passed for gate in gates), gates=gates, marks_hash=marks_hash(marks), values=values,
        trials=trials, metrics=main.metrics, trades=main.trades, benchmark=main.benchmark,
        costs=(CostLine(_ONE, main.metrics.total_return, main.metrics.sharpe),), fees=main.fees,
        slippage=main.slippage, borrowing=main.borrowing, beside=(), overfitting=None,
        outcomes=outcomes(list(returns_of(main).values())), data=main.data, notes=tuple(notes),
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class ValidationParts:
    store: Store[Wish, Verdict]
    trials: TrialBook
    finals: FinalTests
    guard: Guard
    subjects: Subjects
    clock: Clock
    marks: ValidationMarks
    code_version: str
    limits_hash: str


class ValidationService:
    def __init__(self, parts: ValidationParts) -> None:
        self.parts = parts

    async def ask(self, setup: Setup, *, by: UUID, key: str) -> Validation:
        if setup.kind is not Kind.EVENT or setup.cost_multiple != 1:
            raise ValidationError("A check uses the whole trading loop and the usual costs.")
        if setup.end >= in_new_york(self.parts.clock.now()):
            raise ValidationError("The last day of a test must be over.")
        await self.parts.subjects.about(setup.version_id, setup.values)
        await self.parts.finals.still_open(setup.version_id)
        await self.parts.guard.check(setup)
        return await self._add(Wish(setup), by, key)

    async def ask_final(self, check_id: UUID, *, by: UUID, key: str) -> Validation:
        """Once for each strategy, and only after a check that was passed with today's marks and limits."""
        check = await self.get(check_id)
        if check.setup.purpose is not Purpose.CHECK or check.result is None or not check.result.passed:
            raise ValidationError(
                "The final test needs a check that was passed.", code=ErrorCode.INPUT_WRONG_STATE
            )
        rules = (marks_hash(self.parts.marks), self.parts.limits_hash)
        if (check.result.marks_hash, check.limits_hash) != rules:
            raise ValidationError(
                "The pass marks or the limits have changed since this check. Make it again.",
                code=ErrorCode.INPUT_WRONG_STATE,
            )
        old = check.setup.setup
        period = await self.parts.finals.still_open(old.version_id)
        subject = await self.parts.subjects.about(old.version_id, old.values)
        self.parts.finals.refuse_known(subject, period)
        setup = replace(old, start=period.first_day, end=period.last_day)
        return await self._add(Wish(setup, Purpose.FINAL, check_id), by, key)

    async def _add(self, wish: Wish, by: UUID, key: str) -> Validation:
        parts = self.parts
        item = Validation(
            new_id(), wish, State.WAITING, 0.0, "", parts.code_version, parts.limits_hash, by,
            parts.clock.now(), None, None,
        )  # fmt: skip
        return await parts.store.add(item, key)

    async def get(self, item_id: UUID) -> Validation:
        found = await self.parts.store.get(item_id)
        if found is None:
            raise ValidationError("This check does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, version_id: UUID | None = None, limit: int = 50) -> list[Validation]:
        return await self.parts.store.newest(version_id, limit)

    async def stop(self, item_id: UUID) -> Validation:
        await self.get(item_id)
        if not await self.parts.store.stop(item_id, self.parts.clock.now()):
            raise ValidationError("This check has already ended.", code=ErrorCode.INPUT_WRONG_STATE)
        return await self.get(item_id)

    async def trials(self, version_id: UUID) -> Sequence[Trial]:
        return await self.parts.trials.of(await self.parts.subjects.strategy_of(version_id))

    async def period(self, version_id: UUID) -> FinalPeriod | None:
        """Only looks. A look does not fix the days."""
        return await self.parts.finals.saved(version_id)

    async def shows(self, item_id: UUID, version_id: UUID) -> bool:
        """Whether this is a final test of this version that was passed with today's marks and limits."""
        item = await self.parts.store.get(item_id)
        return item is not None and item.setup.setup.version_id == version_id and self._is_proof(item)

    async def proven(self, version_id: UUID, values: Mapping[str, object]) -> bool:
        """Whether these values, and not others, passed the final test. There is at most one."""
        subject = await self.parts.subjects.about(version_id, values)
        period = await self.period(version_id)
        item = await self.parts.store.get(period.used_by) if period and period.used_by else None
        if item is None or item.result is None or item.setup.setup.version_id != version_id:
            return False
        return self._is_proof(item) and item.result.values == subject.values

    def _is_proof(self, item: Validation) -> bool:
        is_final = item.setup.purpose is Purpose.FINAL
        is_passed = item.result is not None and item.result.passed
        same = item.result is not None and item.result.marks_hash == marks_hash(self.parts.marks)
        return is_final and is_passed and same and item.limits_hash == self.parts.limits_hash


class ValidationWorker:
    def __init__(self, service: ValidationService, tester: Tester) -> None:
        self._parts = service.parts
        self._tester = tester

    async def run_next(self) -> bool:
        return await do_next(self._parts.store, self._parts.clock, self._parts.code_version, self._do)

    async def _do(self, item: Validation, tell: Tell) -> Verdict:
        setup = item.setup.setup
        subject = await self._parts.subjects.about(setup.version_id, setup.values)
        if item.setup.purpose is Purpose.FINAL:
            return await self._final(item, subject, tell)
        return await self._check(setup, subject, item.id, tell)

    async def _check(self, setup: Setup, subject: Subject, item_id: UUID, tell: Tell) -> Verdict:
        marks = self._parts.marks
        others = sorted({*_COSTS, marks.profitable_at_cost_multiple} - {_ONE})
        count = 1 + len(others) + len(subject.beside)
        done = 0

        async def told(progress: float) -> None:
            await tell((done + progress) / count)

        main = await self._tester.trial(setup, item_id, told)
        costs = {}
        for multiple in others:
            done += 1
            costs[multiple] = await self._tester.test(replace(setup, cost_multiple=multiple), told)
        beside = []
        for values in subject.beside:
            done += 1
            beside.append(await self._beside(replace(setup, values=values), item_id, told))
        trials = await self._parts.trials.of(subject.strategy_id)
        return assess(Runs(main, {**costs, _ONE: main}, tuple(beside), trials), marks, subject.values)

    async def _beside(self, setup: Setup, item_id: UUID, tell: Tell) -> Beside:
        """A setting that cannot be tested does not earn."""
        try:
            found = await self._tester.trial(setup, item_id, tell)
        except AppError as error:
            return Beside(setup.values, None, error.message)
        return Beside(setup.values, found.metrics.total_return)

    async def _final(self, item: Validation, subject: Subject, tell: Tell) -> Verdict:
        parts, setup = self._parts, item.setup.setup
        period = await parts.finals.period(setup.version_id)
        parts.finals.refuse_known(subject, period)
        others = await parts.finals.others(subject.symbols, period)

        async def take() -> None:
            await parts.finals.take(subject, item.id)

        main = await self._tester.test(setup, tell, take=take)
        fall = main.metrics.drawdown
        gates = judge_final(
            main.metrics.total_return, fall.largest if fall else None, main.trades.trades, parts.marks
        )
        notes = list(main.notes)
        if others:
            notes.append(
                f"Final tests of other strategies used the same prices before: {others}. "
                "Each of them makes a lucky result more likely."
            )
        count = len(await parts.trials.of(subject.strategy_id))
        return _verdict(main, gates, parts.marks, subject.values, count, notes)
