"""Prices and features for models, without a database."""

from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import numpy as np
from backtest_samples import BEGIN, CALENDAR, day_bars
from validation_samples import MARKS, momentum

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar
from quantdesk.features.models import FeatureKind, FeatureRequest, FeatureSpec, FeatureTable, Leak
from quantdesk.history.models import BarSet, Series
from quantdesk.ml.labels import LabelSpec
from quantdesk.ml.model_store import ModelState, SavedModel, unpack
from quantdesk.ml.models import Array, Method, MethodLine, ModelRun, Report, RunState, TradingLine, Wish
from quantdesk.ml.rl_env import Fee
from quantdesk.ml.service import ModelParts, ModelService, ModelWorker, judge, judge_agent
from quantdesk.ml.serving import LIMIT, Answer, ModelSignals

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
        self.saved: dict[UUID, SavedModel] = {}
        self.raw: dict[UUID, bytes] = {}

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

    async def finish(
        self, run_id: UUID, now: datetime, report: Report | None, problem: str,
        made: tuple[SavedModel, bytes] | None = None,
    ) -> None:  # fmt: skip
        state = RunState.DONE if report else RunState.FAILED
        self.items[run_id] = replace(self.items[run_id], state=state, report=report, problem=problem)
        if made is not None:
            model, self.raw[made[0].id] = made
            self.saved[model.id] = replace(model, number=len(self.saved) + 1)

    async def models(self) -> list[SavedModel]:
        return list(self.saved.values())[::-1]

    async def model(self, model_id: UUID) -> SavedModel | None:
        return self.saved.get(model_id)

    async def numbers(self, model_id: UUID) -> bytes:
        return self.raw[model_id]

    async def leave(self, model_id: UUID, state: ModelState, reason: str, now: datetime) -> bool:
        model = self.saved[model_id]
        can = model.state is ModelState.ACTIVE
        if can:
            self.saved[model_id] = replace(model, state=state, reason=reason, changed_at=now)
        return can

    async def stop(self, run_id: UUID, now: datetime) -> bool:
        can = self.items[run_id].state in {RunState.WAITING, RunState.RUNNING}
        if can:
            self.items[run_id] = replace(self.items[run_id], state=RunState.STOPPED)
        return can


class CentFees:
    """A cent for each share."""

    async def of(self, instrument_id: UUID) -> Fee:
        return lambda is_buy, shares, price, day: shares * 0.01


class ModelDesk:
    def __init__(self, *closes: Sequence[float], wait: timedelta = timedelta(days=400)) -> None:
        """`wait` is the time since the last price."""
        self.shelf = Shelf({uuid4(): line for line in closes})
        self.runs = Runs()
        last = max(line[-1].end for line in self.shelf.bars_of.values())
        self.clock = SimulatedClock(last + wait)
        self.parts = ModelParts(self.runs, self.shelf, self.shelf, CentFees(), self.clock, MARKS, 0.05, "1")
        self.service, self.worker = ModelService(self.parts, self.runs), ModelWorker(self.parts)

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


class ServedModel:
    """One model that learned from the first 600 days. After them there are 300 newer ones."""

    def __init__(self, desk: ModelDesk) -> None:
        self.shelf, self.runs, self.clock, self.parts = desk.shelf, desk.runs, desk.clock, desk.parts
        ((self.id, _),) = desk.runs.saved.items()
        ((self.item, self.bars),) = desk.shelf.bars_of.items()

    @property
    def model(self) -> SavedModel:
        return self.runs.saved[self.id]

    @property
    def raw(self) -> bytes:
        return self.runs.raw[self.id]

    @property
    def weights(self) -> Array:
        return unpack(self.raw, self.model.sha256)[-1].starts[0]["weights"]

    def keep(self, raw: bytes, sha256: str) -> None:
        self.runs.raw[self.id] = raw
        self.runs.saved[self.id] = replace(self.model, sha256=sha256)

    def copy(self) -> "ServedModel":
        """So that a test can break it."""
        desk = ModelDesk([float(bar.close) for bar in self.bars], wait=timedelta(hours=1))
        desk.shelf.bars_of = {self.item: list(self.bars)}
        desk.runs.saved, desk.runs.raw = dict(self.runs.saved), dict(self.runs.raw)
        return ServedModel(desk)

    def signals(self, limit: timedelta = LIMIT) -> ModelSignals:
        return ModelSignals(self.parts, self.runs, CALENDAR, limit)

    async def now(self) -> Answer:
        return await self.signals().read(self.item, self.id, self.clock.now())


async def served(method: Method = Method.LOGISTIC, *, passes: bool = False) -> ServedModel:
    """With `passes` the method is kept although it learned too little to be good."""
    desk = ModelDesk(momentum(900, 3), wait=timedelta(hours=1))
    ((_, line),) = desk.shelf.bars_of.items()

    def only(*args: Any) -> tuple[MethodLine, ...]:
        return tuple(replace(found, passed=found.method is method) for found in judge(*args))

    def always(*args: Any) -> TradingLine:
        return replace(judge_agent(*args), passed=True)

    changed: dict[str, Any] = {"judge": only, "judge_agent": always} if passes else {}
    with patch.multiple("quantdesk.ml.service", **changed) if changed else nullcontext():
        await desk.report(methods=(method,), end=line[599].start.date(), parts=2 if passes else 4)
    return ServedModel(desk)
