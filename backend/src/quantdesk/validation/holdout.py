"""Keeps the prices of the final test away from research, and lets each strategy use them once."""

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from quantdesk.backtest.models import Setup, in_new_york
from quantdesk.core.clock import Clock
from quantdesk.core.errors import ErrorCode
from quantdesk.validation.errors import HoldoutError
from quantdesk.validation.models import FinalPeriod, Subject
from quantdesk.validation.ports import FinalStore, Subjects

KEPT = timedelta(days=365)
"""The last year before the first test with a strategy (my choice)."""


class FinalTests:
    """Asked before every backtest, check and search. The days are fixed by the first wish, not later."""

    def __init__(self, store: FinalStore, subjects: Subjects, clock: Clock) -> None:
        self._store = store
        self._subjects = subjects
        self._clock = clock

    async def period(self, version_id: UUID) -> FinalPeriod:
        now = self._clock.now()
        today = in_new_york(now)
        strategy_id = await self._subjects.strategy_of(version_id)
        return await self._store.open(FinalPeriod(strategy_id, today - KEPT, today - timedelta(days=1), now))

    async def saved(self, version_id: UUID) -> FinalPeriod | None:
        return await self._store.get(await self._subjects.strategy_of(version_id))

    async def check(self, setup: Setup) -> None:
        period = await self.period(setup.version_id)
        if setup.end >= period.first_day:
            last = period.first_day - timedelta(days=1)
            raise HoldoutError(
                f"The prices from {period.first_day} on are kept for the final test of this strategy.",
                code=ErrorCode.HOLDOUT_USED,
                action=f"End the test on {last} or before.",
            )

    async def still_open(self, version_id: UUID) -> FinalPeriod:
        period = await self.period(version_id)
        if period.used_by is not None:
            raise _used()
        return period

    def refuse_known(self, subject: Subject, period: FinalPeriod) -> None:
        if subject.models_until is not None and subject.models_until >= period.first_day:
            raise HoldoutError(
                f"A model of this strategy learned until {subject.models_until}. The final test begins on "
                f"{period.first_day}, so the model would know a part of it.",
                code=ErrorCode.HOLDOUT_USED,
                action="Use a model that learned only from the days before.",
            )

    async def take(self, subject: Subject, used_by: UUID) -> None:
        """From now on nobody else gets it, whatever happens to the test."""
        now = self._clock.now()
        if not await self._store.use(subject.strategy_id, used_by, subject.rules, subject.symbols, now):
            raise _used()

    async def others(self, symbols: Sequence[UUID], period: FinalPeriod) -> int:
        return await self._store.used_for(symbols, period)


def _used() -> HoldoutError:
    return HoldoutError(
        "The final test of this strategy, or of one with the same rules, was already made.",
        code=ErrorCode.HOLDOUT_USED,
        action="A second look at the same prices proves nothing. Begin with a new idea.",
    )
