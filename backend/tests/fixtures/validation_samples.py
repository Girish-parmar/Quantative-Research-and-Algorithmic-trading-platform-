"""Checks without a database: the real service and worker with everything kept in memory."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import numpy as np
from backtest_samples import BEGIN, CLOSE, average, day_bars, play
from engine_samples import _Indicators, _NoMeasures, _Symbols, compare, rules

from quantdesk.apps.wiring import StrategySubjects
from quantdesk.backtest.models import Asked, Kind, Result, Setup, State
from quantdesk.backtest.ports import Take, Tell
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import ValidationMarks
from quantdesk.core.domain import Bar
from quantdesk.core.errors import AppError
from quantdesk.ml.model_store import ModelState, SavedModel
from quantdesk.strategies.compiler import Compiler
from quantdesk.strategies.schema import read
from quantdesk.validation.holdout import FinalTests
from quantdesk.validation.models import FinalPeriod, Trial, TrialState, Verdict, Wish
from quantdesk.validation.service import ValidationParts, ValidationService, ValidationWorker
from quantdesk.validation.trials import TrialBook

OWNER = uuid4()
MARKS = ValidationMarks(
    min_closed_trades=30, min_t_statistic=D(2), min_deflated_sharpe_probability=D("0.95"),
    max_overfitting_probability=D("0.2"), profitable_at_cost_multiple=D(2),
    min_profitable_neighbours=D("0.6"), max_drawdown=D("0.25"), must_beat_benchmark_sharpe=True,
)  # fmt: skip


def trend(**changes: Any) -> dict[str, Any]:
    """Buy above the average of some days, and leave below it."""
    line = {"indicator": "sma", "period": "$days"}
    base: dict[str, Any] = {
        "timeframe": "1d", "entry": compare(CLOSE, ">", line), "exit": compare(CLOSE, "<", line),
        "stop_loss_pct": None, "sizing": {"method": "share_of_equity", "share": 0.009},
        "parameters": {"days": {"type": "int", "default": 5, "min": 3, "max": 20, "step": 1}},
    }  # fmt: skip
    return rules(**(base | changes))


def without_parameters() -> dict[str, Any]:
    return trend(parameters={}, entry=compare(CLOSE, ">", average(5)), exit=compare(CLOSE, "<", average(5)))


def momentum(count: int, seed: int, strength: float = 0.75) -> list[float]:
    """Each day tends to go on like the day before it, so following it has a real edge."""
    steps, change = np.random.default_rng(seed).normal(0, 0.007, count), 0.0
    found, price = [], 100.0
    for step in steps:
        change = strength * change + float(step)
        price *= 1 + change
        found.append(round(price, 2))
    return found


class Queue:
    """What the table does, without its details."""

    def __init__(self) -> None:
        self.items: dict[UUID, Asked[Wish, Verdict]] = {}
        self.keys: dict[str, UUID] = {}
        self.told: list[float] = []

    async def add(self, item: Asked[Wish, Verdict], key: str) -> Asked[Wish, Verdict]:
        self.items.setdefault(self.keys.setdefault(key, item.id), item)
        return self.items[self.keys[key]]

    async def get(self, item_id: UUID) -> Asked[Wish, Verdict] | None:
        return self.items.get(item_id)

    async def newest(self, version_id: UUID | None, limit: int) -> list[Asked[Wish, Verdict]]:
        return list(self.items.values())[:limit]

    async def claim(self, now: datetime, code_version: str) -> Asked[Wish, Verdict] | None:
        for item in self.items.values():
            if item.state is State.WAITING:
                self.items[item.id] = replace(item, state=State.RUNNING)
                return item
        return None

    async def tell(self, item_id: UUID, progress: float, now: datetime) -> bool:
        self.told.append(progress)
        return self.items[item_id].state is State.RUNNING

    async def finish(self, item_id: UUID, now: datetime, result: Verdict | None, problem: str) -> None:
        state = State.DONE if result else State.FAILED
        self.items[item_id] = replace(self.items[item_id], state=state, result=result, problem=problem)

    async def stop(self, item_id: UUID, now: datetime) -> bool:
        can = self.items[item_id].state in {State.WAITING, State.RUNNING}
        if can:
            self.items[item_id] = replace(self.items[item_id], state=State.STOPPED)
        return can


class Attempts:
    def __init__(self) -> None:
        self.items: dict[UUID, Trial] = {}

    async def add(self, item: Trial) -> UUID:
        for known in self.items.values():
            if (known.strategy_id, known.fingerprint) == (item.strategy_id, item.fingerprint):
                return known.id
        self.items[item.id] = item
        return item.id

    async def end(self, item: Trial) -> None:
        if self.items[item.id].state is not TrialState.DONE:
            self.items[item.id] = item

    async def get(self, trial_id: UUID) -> Trial | None:
        return self.items.get(trial_id)

    async def count(self, strategy_id: UUID) -> int:
        return len(await self.of(strategy_id))

    async def of(self, strategy_id: UUID) -> list[Trial]:
        return [item for item in self.items.values() if item.strategy_id == strategy_id]


class Finals:
    def __init__(self) -> None:
        self.items: dict[UUID, FinalPeriod] = {}
        self.rules: dict[str, UUID] = {}

    async def open(self, item: FinalPeriod) -> FinalPeriod:
        return self.items.setdefault(item.strategy_id, item)

    async def get(self, strategy_id: UUID) -> FinalPeriod | None:
        return self.items.get(strategy_id)

    async def use(
        self, strategy_id: UUID, used_by: UUID, rules: str, symbols: Sequence[UUID], now: datetime
    ) -> bool:
        if self.items[strategy_id].used_by is None and rules not in self.rules:
            self.rules[rules] = used_by
            self.items[strategy_id] = replace(self.items[strategy_id], used_by=used_by, used_at=now)
        return self.items[strategy_id].used_by == used_by

    async def used_for(self, symbols: Sequence[UUID], period: FinalPeriod) -> int:
        return sum(i.used_by is not None and i.strategy_id != period.strategy_id for i in self.items.values())


@dataclass(frozen=True)
class _Version:
    strategy_id: UUID
    document: Any
    instrument_ids: tuple[UUID, ...]


class _Strategies:
    def __init__(self) -> None:
        indicators: Any = _Indicators()
        measures: Any = _NoMeasures()
        self.compiler = Compiler(indicators, measures, _Symbols())  # type: ignore[arg-type]
        self.versions: dict[UUID, _Version] = {}

    async def get(self, version_id: UUID) -> _Version:
        return self.versions[version_id]


@dataclass
class Tester:
    """Plays on given prices. `fast` leaves out stops and costs, so it is kinder than the real one."""

    desk: "Desk"
    bars: Sequence[Bar]
    fast: bool
    first: int = 40
    asked: list[Setup] = field(default_factory=list)

    async def trial(self, setup: Setup, source_id: UUID, tell: Tell) -> Result:
        trial_id = await self.desk.trials.begin(setup, source_id)
        try:
            result = await self.test(setup, tell)
        except AppError as error:
            await self.desk.trials.end(trial_id, None, error.message)
            raise
        await self.desk.trials.end(trial_id, result, "")
        return result

    async def test(self, setup: Setup, tell: Tell, *, take: Take | None = None) -> Result:
        self.asked.append(setup)
        await tell(0.5)
        if take is not None:
            await take()
        document = self.desk.documents[setup.version_id]
        return await play(
            document, self.bars, self.first, values=setup.values, cost_multiple=setup.cost_multiple,
            kind=Kind.FAST if self.fast else Kind.EVENT,
        )  # fmt: skip


class Models:
    """What strategies use. A test puts its models here."""

    def __init__(self) -> None:
        self.items: dict[UUID, SavedModel] = {}

    async def models(self) -> list[SavedModel]:
        return list(self.items.values())

    async def model(self, model_id: UUID) -> SavedModel | None:
        return self.items.get(model_id)

    async def numbers(self, model_id: UUID) -> bytes:
        return b""

    async def leave(self, model_id: UUID, state: ModelState, reason: str, now: datetime) -> bool:
        return False


class Desk:
    def __init__(self, bars: Sequence[Bar], *, fast: bool = False) -> None:
        self.clock = SimulatedClock(BEGIN + timedelta(days=1600))
        self.documents: dict[UUID, dict[str, Any]] = {}
        self.strategies = _Strategies()
        strategies: Any = self.strategies
        self.models = Models()
        subjects = StrategySubjects(strategies, self.models)
        self.queue, self.attempts, self.finals = Queue(), Attempts(), Finals()
        self.trials = TrialBook(self.attempts, subjects, self.clock, "1")
        finals = FinalTests(self.finals, subjects, self.clock)
        self.service = ValidationService(
            ValidationParts(
                self.queue, self.trials, finals, finals, subjects, self.clock, MARKS, "1", "limits"
            )
        )
        self.tester = Tester(self, bars, fast)
        self.worker = ValidationWorker(self.service, self.tester)

    async def strategy(self, document: dict[str, Any], strategy_id: UUID | None = None) -> UUID:
        fixed, ids = await self.strategies.compiler.fix(read(document), BEGIN)
        version_id = uuid4()
        self.strategies.versions[version_id] = _Version(strategy_id or uuid4(), fixed, ids)
        self.documents[version_id] = document
        return version_id

    def setup(self, version_id: UUID, **changes: Any) -> Setup:
        start = BEGIN.date() + timedelta(days=60)
        base: dict[str, Any] = {
            "version_id": version_id, "values": {}, "start": start, "end": start + timedelta(days=700),
            "cash": D(100_000),
        }  # fmt: skip
        return Setup(**(base | changes))

    async def done(self, item: Asked[Wish, Verdict]) -> Asked[Wish, Verdict]:
        assert await self.worker.run_next()
        return self.queue.items[item.id]

    async def check(self, version_id: UUID, values: Mapping[str, object] | None = None) -> Verdict:
        setup = self.setup(version_id, values=values or {})
        found = await self.done(await self.service.ask(setup, by=OWNER, key=str(uuid4())))
        assert found.result is not None, found.problem
        return found.result


def desk_with(closes: Sequence[float], *, fast: bool = False) -> Desk:
    return Desk(day_bars(closes), fast=fast)
