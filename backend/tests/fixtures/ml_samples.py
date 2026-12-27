"""Prices and features for models, without a database."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import numpy as np
from backtest_samples import BEGIN, day_bars
from validation_samples import MARKS

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.features.models import FeatureKind, FeatureRequest, FeatureSpec, FeatureTable, Leak
from quantdesk.history.models import Adjustment, BarSet, Series
from quantdesk.ml.labels import LabelSpec
from quantdesk.ml.models import Method, ModelRun, Report, RunState, Wish
from quantdesk.ml.service import ModelParts, ModelService, ModelWorker

OWNER = uuid4()
SPECS = (
    FeatureSpec("one_day", FeatureKind.RETURN),
    FeatureSpec("five_days", FeatureKind.RETURN, bars=5),
)


class Shelf:
    """Saved prices, and the features `return` made from them."""

    def __init__(self, closes: Mapping[UUID, Sequence[float]]) -> None:
        self.bars_of = {key: day_bars(line, key) for key, line in closes.items()}
        self.leaks: list[Leak] = []

    def _known(self, key: UUID, start: datetime, as_of: datetime) -> tuple[Bar, ...]:
        return tuple(b for b in self.bars_of[key] if b.start >= start and b.available_at <= as_of)

    async def bars(
        self, series: Series, start: datetime, end: datetime, *, as_of: datetime, version: UUID | None = None
    ) -> BarSet:
        found = self._known(series.instrument_id, start, as_of)
        return BarSet(series, as_of, found, UUID(int=1), "prices", 0)

    async def build(self, request: FeatureRequest, *, as_of: datetime) -> FeatureTable:
        bars = self._known(request.series.instrument_id, request.start, as_of)
        close = np.log([float(bar.close) for bar in bars])
        columns = []
        for spec in request.specs:
            line = np.full(len(close), np.nan)
            line[spec.bars :] = close[spec.bars :] - close[: -spec.bars]
            columns.append(line)
        return FeatureTable(
            request.series.instrument_id, as_of, tuple(bar.available_at for bar in bars),
            tuple(spec.name for spec in request.specs), np.stack(columns, axis=1), "prices", UUID(int=1),
        )  # fmt: skip

    async def check(self, request: FeatureRequest, *, as_of: datetime) -> list[Leak]:
        return self.leaks


class Runs:
    """What the table does, without its details."""

    def __init__(self) -> None:
        self.items: dict[UUID, ModelRun] = {}
        self.keys: dict[str, UUID] = {}
        self.told: list[float] = []

    async def add(self, item: ModelRun, key: str) -> ModelRun:
        self.items.setdefault(self.keys.setdefault(key, item.id), item)
        return self.items[self.keys[key]]

    async def get(self, run_id: UUID) -> ModelRun | None:
        return self.items.get(run_id)

    async def newest(self, limit: int) -> list[ModelRun]:
        return list(self.items.values())[:limit]

    async def wishes(self) -> list[Wish]:
        return [item.wish for item in self.items.values()]

    async def claim(self, now: datetime, code_version: str) -> ModelRun | None:
        for item in self.items.values():
            if item.state is RunState.WAITING:
                self.items[item.id] = replace(item, state=RunState.RUNNING)
                return item
        return None

    async def tell(self, run_id: UUID, progress: float, now: datetime) -> bool:
        self.told.append(progress)
        return self.items[run_id].state is RunState.RUNNING

    async def finish(self, run_id: UUID, now: datetime, report: Report | None, problem: str) -> None:
        state = RunState.DONE if report else RunState.FAILED
        self.items[run_id] = replace(self.items[run_id], state=state, report=report, problem=problem)

    async def stop(self, run_id: UUID, now: datetime) -> bool:
        can = self.items[run_id].state in {RunState.WAITING, RunState.RUNNING}
        if can:
            self.items[run_id] = replace(self.items[run_id], state=RunState.STOPPED)
        return can


class ModelDesk:
    def __init__(self, *closes: Sequence[float]) -> None:
        self.shelf = Shelf({uuid4(): line for line in closes})
        self.runs = Runs()
        last = max(line[-1].end for line in self.shelf.bars_of.values())
        self.clock = SimulatedClock(last + timedelta(days=400))
        parts = ModelParts(self.runs, self.shelf, self.shelf, self.clock, MARKS, 0.05, "1")
        self.service, self.worker = ModelService(parts), ModelWorker(parts)

    def wish(self, **changes: Any) -> Wish:
        lines = list(self.shelf.bars_of.values())
        base: dict[str, Any] = {
            "instrument_ids": tuple(self.shelf.bars_of), "start": BEGIN.date(),
            "end": max(line[-1].end for line in lines).date(), "features": SPECS, "label": LabelSpec(bars=1),
            "methods": (Method.LOGISTIC,), "source": "sample",
        }  # fmt: skip
        return Wish(**(base | changes))

    async def run(self, **changes: Any) -> ModelRun:
        item = await self.service.ask(self.wish(**changes), by=OWNER, key=str(uuid4()))
        assert await self.worker.run_next()
        return await self.service.get(item.id)

    async def report(self, **changes: Any) -> Report:
        found = await self.run(**changes)
        assert found.report is not None, found.problem
        return found.report


def series(key: UUID) -> Series:
    return Series(key, Timeframe.D1, "sample", Adjustment.SPLIT)


def midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)
