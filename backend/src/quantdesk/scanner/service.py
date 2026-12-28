"""Save scans and run them. A scan only looks. It has no way to place an order."""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from time import perf_counter
from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.indicators.ports import IndicatorReader
from quantdesk.scanner.conditions import Answer, Condition, ConditionEngine, Operand
from quantdesk.scanner.errors import ScanError
from quantdesk.scanner.models import TIME_BUDGET, Scan, ScanDraft, ScanResult
from quantdesk.scanner.ports import BarReader, MeasureReader
from quantdesk.scanner.repository import ScanRepository

_LOGGER = logging.getLogger(__name__)

_READ_AT_ONCE = 100
_AT_ONCE = 25
"""Instruments worked out in one step. Between two steps the application can answer others."""


class ScannerService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        bars: BarReader,
        indicators: IndicatorReader,
        measures: MeasureReader,
        budget: timedelta = TIME_BUDGET,
    ) -> None:
        self._database = database
        self._clock = clock
        self._budget = budget
        self.bars = bars
        self.engine = ConditionEngine(indicators, measures)
        self._turn = asyncio.Lock()

    # ---- saved scans ----

    async def save(self, draft: ScanDraft, *, by: UUID) -> Scan:
        """Add the next version, or return the newest one if nothing changed."""
        values = draft.space.check(draft.values)
        condition = await self.engine.fix(draft.condition, values)
        rank_by = None if draft.rank_by is None else await self.engine.fix_operand(draft.rank_by, values)
        fixed = replace(draft, condition=condition, rank_by=rank_by, values=values)
        async with self._database.transaction() as session:
            repository = ScanRepository(session)
            await repository.lock(draft.name)
            newest = await repository.newest(draft.name)
            if newest is not None and newest.draft == fixed:
                return newest
            version = newest.version + 1 if newest else 1
            return await repository.add(new_id(), version, fixed, by, self._clock.now())

    async def get(self, scan_id: UUID) -> Scan:
        async with self._database.transaction() as session:
            found = await ScanRepository(session).get(scan_id)
        if found is None:
            raise ScanError("This scan does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def all(self) -> list[Scan]:
        async with self._database.transaction() as session:
            return await ScanRepository(session).all()

    # ---- running ----

    async def run(self, scan_id: UUID, *, as_of: datetime | None = None) -> ScanResult:
        """One scan at a time. A second one waits for its turn."""
        as_of = as_of or self._clock.now()
        if as_of > self._clock.now():
            raise ScanError("The future is not known yet.")
        scan = await self.get(scan_id)
        condition = await self.engine.prepare(scan.bound_condition)
        rank_by = scan.bound_rank
        if rank_by is not None:
            rank_by = await self.engine.prepare_operand(rank_by)
        async with self._turn:
            begin = perf_counter()
            answers = await self._look(scan.draft, condition, rank_by, as_of)
        finished = {answer.instrument_id for answer in answers}
        return ScanResult(
            scan.id,
            as_of,
            _ranked([a for a in answers if a.met], highest_first=scan.draft.highest_first),
            tuple(a for a in answers if not a.met),
            tuple(item for item in scan.draft.instrument_ids if item not in finished),
            perf_counter() - begin,
        )

    async def _look(
        self, draft: ScanDraft, condition: Condition, rank_by: Operand | None, as_of: datetime
    ) -> list[Answer]:
        """Stops when the time is over, and keeps what is finished."""
        extra = () if rank_by is None else (rank_by,)
        needed = await self.engine.bars_needed(condition, *extra)
        answers: list[Answer] = []
        try:
            async with asyncio.timeout(self._budget.total_seconds()):
                for ids in _parts(draft.instrument_ids, _READ_AT_ONCE):
                    views = await self.bars.recent(
                        ids, draft.timeframe, draft.source, draft.prices, needed, as_of=as_of
                    )
                    for part in _parts(views, _AT_ONCE):
                        async for answer in self.engine.stream(condition, part, rank_by=rank_by):
                            answers.append(answer)
                        await asyncio.sleep(0)
        except TimeoutError:  # the result names what is missing
            _LOGGER.warning(
                "A scan ran out of time: %s of %s instruments were finished.",
                len(answers),
                len(draft.instrument_ids),
            )
        return answers


def _parts[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[start : start + size] for start in range(0, len(items), size)]


def _ranked(answers: list[Answer], *, highest_first: bool) -> tuple[Answer, ...]:
    def place(answer: Answer) -> tuple[bool, float]:
        value = answer.rank_value
        return value is None, 0.0 if value is None else -value if highest_first else value

    return tuple(sorted(answers, key=place))
