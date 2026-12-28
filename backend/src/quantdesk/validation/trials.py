"""Counts every attempt with a strategy, also failed and stopped ones."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from itertools import pairwise
from uuid import UUID

from quantdesk.backtest.models import Result, Setup
from quantdesk.core.clock import Clock
from quantdesk.core.ids import new_id
from quantdesk.performance.metrics import daily_returns
from quantdesk.validation.models import Trial, TrialState
from quantdesk.validation.ports import Subjects, TrialStore
from quantdesk.validation.statistics import sharpe


def returns_of(result: Result) -> dict[date, float]:
    """For each day of the test."""
    pairs = pairwise(result.days)
    return {now.day: change for before, now in pairs for change in daily_returns((before, now))}


def fingerprint(setup: Setup, values: str) -> str:
    """Costs and cash are not in it: a cost stress asks about the same idea again."""
    parts = (setup.version_id, values, setup.start, setup.end, setup.kind)
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


class TrialBook:
    def __init__(self, store: TrialStore, subjects: Subjects, clock: Clock, code_version: str) -> None:
        self._store = store
        self._subjects = subjects
        self._clock = clock
        self._code_version = code_version

    async def begin(self, setup: Setup, source_id: UUID) -> UUID:
        """Values that the rules refuse count too, so nothing is checked here."""
        strategy_id = await self._subjects.strategy_of(setup.version_id)
        values = await self._subjects.written(setup.version_id, setup.values)
        return await self._store.add(
            Trial(
                new_id(), strategy_id, setup.version_id, fingerprint(setup, values),
                values, setup.start, setup.end, setup.kind, source_id, self._code_version,
                self._clock.now(),
            )
        )  # fmt: skip

    async def end(self, trial_id: UUID, result: Result | None, problem: str) -> None:
        item = await self._store.get(trial_id)
        if item is None:
            raise RuntimeError("An attempt that never began cannot end.")
        if result is None:
            await self._store.end(replace(item, state=TrialState.FAILED, problem=problem[:500]))
            return
        returns = returns_of(result)
        await self._store.end(
            replace(
                item, state=TrialState.DONE, problem="", trades=result.trades.trades,
                total_return=result.metrics.total_return, sharpe=sharpe(list(returns.values())),
                returns=returns, data=dict(result.data),
            )
        )  # fmt: skip

    async def count(self, version_id: UUID) -> int:
        return await self._store.count(await self._subjects.strategy_of(version_id))

    async def of(self, strategy_id: UUID) -> Sequence[Trial]:
        return await self._store.of(strategy_id)


def known(trials: Sequence[Trial]) -> tuple[list[float], list[Mapping[date, float]]]:
    """The Sharpe ratios and the daily returns of those that have them."""
    done = [item for item in trials if item.state is TrialState.DONE]
    sharpes = [item.sharpe for item in done if item.sharpe is not None]
    return sharpes, [item.returns for item in done if item.returns]
