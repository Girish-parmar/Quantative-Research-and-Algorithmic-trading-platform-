"""Searches for good settings, on prices before those of the final test. A result is only a proposal.

The best of many attempts always looks good. So every attempt is counted, and the report shows how the choice
would have worked on days that it did not know.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from uuid import UUID

import numpy as np

from quantdesk.backtest.models import Result, Setup, State, in_new_york
from quantdesk.backtest.ports import Store, Tell
from quantdesk.backtest.service import do_next
from quantdesk.core.clock import Clock
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.optimize.errors import OptimizeError
from quantdesk.optimize.models import Attempt, Optimization, Report, Step, Walk, Wish
from quantdesk.optimize.ports import Spaces
from quantdesk.optimize.search import Search, Values, proposals
from quantdesk.optimize.sensitivity import Heatmap, Tried, heatmap, influence, steadiness
from quantdesk.parameters.models import Space
from quantdesk.validation.errors import HoldoutError
from quantdesk.validation.holdout import FinalTests
from quantdesk.validation.models import Trial
from quantdesk.validation.ports import Subjects, Tester
from quantdesk.validation.splits import walk_forward
from quantdesk.validation.statistics import deflated, overfitting, sharpe, table_of
from quantdesk.validation.trials import TrialBook, known, returns_of

FEWEST_TRADES = 10
"""A setting with fewer closed trades gets no score, so that one lucky trade never wins (my choice)."""
_STEPS = 4
_FEWEST_DAYS = 30
type _Line = tuple[Values, Mapping[date, float]]


def walk(lines: Sequence[_Line], steps: int = _STEPS) -> Walk | None:
    """Choose on the first half of the days, use the choice on the next part, and choose again.

    One day between both is used for nothing, because a trade can go on over it.
    """
    days = sorted(set.intersection(*(set(returns) for _, returns in lines))) if lines else []
    if len(lines) < 2 or len(days) < 2 * _FEWEST_DAYS:
        return None
    table = table_of([returns for _, returns in lines], days)
    found, chain = [], []
    for split in walk_forward(len(days), steps, first=len(days) // 2, gap=1):
        scores = [sharpe(column) for column in table[list(split.train)].T]
        best = int(np.argmax(scores))
        after = table[list(split.test), best]
        chain += list(after)
        total = float(np.prod(1 + after) - 1)
        first, last = days[split.test[0]], days[split.test[-1]]
        found.append(Step(first, last, lines[best][0], scores[best], total))
    return Walk(tuple(found), sharpe(chain), float(np.prod(1 + np.array(chain)) - 1))


@dataclass(frozen=True, slots=True)
class OptimizeParts:
    store: Store[Wish, Report]
    spaces: Spaces
    subjects: Subjects
    trials: TrialBook
    finals: FinalTests
    clock: Clock
    code_version: str
    limits_hash: str


class OptimizeService:
    def __init__(self, parts: OptimizeParts) -> None:
        self.parts = parts

    async def ask(self, wish: Wish, *, by: UUID, key: str) -> Optimization:
        parts, now = self.parts, self.parts.clock.now()
        if wish.setup.end >= in_new_york(now):
            raise OptimizeError("The last day of a search must be over.")
        await self.begin(wish)
        item = Optimization(
            new_id(), wish, State.WAITING, 0.0, "", parts.code_version, parts.limits_hash, by, now, None, None
        )
        return await parts.store.add(item, key)

    async def begin(self, wish: Wish) -> tuple[Space, Search]:
        """Asked at the wish and again before the first attempt."""
        await self.parts.finals.still_open(wish.setup.version_id)
        await self.parts.finals.check(wish.setup)
        space = await self.parts.spaces.space_of(wish.setup.version_id)
        fixed = space.check(wish.setup.values)
        return space, proposals(wish.method, space, fixed, wish.names, wish.count, wish.seed)

    async def get(self, item_id: UUID) -> Optimization:
        found = await self.parts.store.get(item_id)
        if found is None:
            raise OptimizeError("This search does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, version_id: UUID | None = None, limit: int = 50) -> list[Optimization]:
        return await self.parts.store.newest(version_id, limit)

    async def stop(self, item_id: UUID) -> Optimization:
        await self.get(item_id)
        if not await self.parts.store.stop(item_id, self.parts.clock.now()):
            raise OptimizeError("This search has already ended.", code=ErrorCode.INPUT_WRONG_STATE)
        return await self.get(item_id)

    async def map(self, item_id: UUID, across: str, down: str) -> Heatmap:
        item = await self.get(item_id)
        if item.result is None:
            raise OptimizeError("This search has no result.", code=ErrorCode.INPUT_WRONG_STATE)
        space = await self.parts.spaces.space_of(item.setup.setup.version_id)
        results = [Tried(space.check(one.values), one.score) for one in item.result.attempts]
        return heatmap(space, results, across, down)


class OptimizeWorker:
    def __init__(self, service: OptimizeService, tester: Tester) -> None:
        self._service = service
        self._parts = service.parts
        self._tester = tester

    async def run_next(self) -> bool:
        return await do_next(self._parts.store, self._parts.clock, self._parts.code_version, self._do)

    async def _do(self, item: Optimization, tell: Tell) -> Report:
        wish = item.setup
        space, search = await self._service.begin(wish)
        tried: list[Values] = []
        attempts: list[Attempt] = []
        lines: list[_Line] = []
        data: dict[str, str] = {}
        notes: dict[str, None] = {}

        async def told(progress: float) -> None:
            await tell((len(tried) + progress) / wish.count)

        while (values := search(tried, [one.score for one in attempts])) is not None:
            result, attempt = await self._try(replace(wish.setup, values=values), values, item.id, told)
            tried.append(values)
            attempts.append(attempt)
            if result is not None:
                data |= result.data
                notes |= dict.fromkeys(result.notes)
            if result is not None and attempt.score is not None:
                lines.append((values, returns_of(result)))
        subject = await self._parts.subjects.strategy_of(wish.setup.version_id)
        trials = await self._parts.trials.of(subject)
        report = _report(space, wish, tried, attempts, lines, trials)
        return replace(report, data=data, notes=(*notes, *report.notes))

    async def _try(
        self, setup: Setup, values: Values, source_id: UUID, tell: Tell
    ) -> tuple[Result | None, Attempt]:
        """A setting that cannot be tested is an attempt as well."""
        try:
            result = await self._tester.trial(setup, source_id, tell)
        except HoldoutError:
            raise
        except AppError as error:
            return None, Attempt(values, None, problem=error.message)
        trades, fall = result.trades.trades, result.metrics.drawdown
        score = sharpe(list(returns_of(result).values())) if trades >= FEWEST_TRADES else None
        problem = "" if score is not None else f"Fewer than {FEWEST_TRADES} closed trades."
        costs = result.fees + result.slippage + result.borrowing
        return result, Attempt(
            values, score, result.metrics.total_return, fall.largest if fall else None, trades, costs, problem
        )


def _report(
    space: Space, wish: Wish, tried: Sequence[Values], attempts: Sequence[Attempt], lines: Sequence[_Line],
    trials: Sequence[Trial],
) -> Report:  # fmt: skip
    """Every attempt with this strategy counts, not only those of this search."""
    results = [Tried(values, one.score) for values, one in zip(tried, attempts, strict=True)]
    scored = {place: one.score for place, one in enumerate(attempts) if one.score is not None}
    best = max(scored, key=lambda place: scored[place]) if scored else None
    notes = [
        f"The best of {len(trials)} attempts looks good by chance alone. Make a check before you use it."
    ]
    sure = luck = around = None
    if best is None:
        notes = ["No setting has a score."]
    else:
        returns = next(line for values, line in lines if values == tried[best])
        sharpes, all_lines = known(trials)
        sure = deflated(list(returns.values()), len(trials), sharpes)
        luck = overfitting(table_of(all_lines, list(returns)))
        around = steadiness(space, results, results[best])
    return Report(
        attempts=tuple(attempts), best=best, trials=len(trials), deflated=sure, overfitting=luck,
        steadiness=around, influence=influence(results, wish.names), walk=walk(lines), data={},
        notes=tuple(notes),
    )  # fmt: skip
