"""The engine with real rules, risk, orders and ledger arithmetic, and a simulated broker. All in memory."""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

from order_samples import ACCOUNT, ACME, ITEMS, NOW, OTHER, STRATEGY, Desk
from risk_samples import limits

from quantdesk.apps.wiring import LedgerTrades
from quantdesk.core.domain import Bar, Mode, OrderState, Timeframe
from quantdesk.execution.engine import Engine, EngineParts
from quantdesk.execution.models import Turn
from quantdesk.execution.service import OrderPlanner
from quantdesk.indicators.builtin import BUILT_IN
from quantdesk.indicators.models import Bars, IndicatorInfo
from quantdesk.indicators.registry import Registry
from quantdesk.instruments.models import Instrument, Source
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.orders.models import SavedOrder
from quantdesk.scanner.conditions import View
from quantdesk.sizing.service import SizingService
from quantdesk.strategies.compiler import Compiler
from quantdesk.strategies.evaluator import Evaluator
from quantdesk.strategies.models import Action, Deployment, Emergency, Moment, OptionQuote, Ready, Run, Stage
from quantdesk.strategies.repository import ActionsInMemory
from quantdesk.strategies.schema import read
from quantdesk.strategies.service import StrategyRunner
from quantdesk.volatility.models import Measure

MINUTE, SECOND = timedelta(minutes=1), timedelta(seconds=1)
CALENDAR = UsCalendar()
PRICE = {"price": "close"}


def compare(left: object, op: str, right: object) -> dict[str, object]:
    return {"left": left, "op": op, "right": right}


def rules(**changes: Any) -> dict[str, Any]:
    """Buy above 105, leave below 95."""
    one: dict[str, Any] = {
        "id": "main", "entry": compare(PRICE, ">", 105), "exit": compare(PRICE, "<", 95),
        "legs": [{"kind": "share", "side": "buy"}],
        "sizing": {"method": "share_of_equity", "share": 0.02}, "stop_loss_pct": 0.05,
    }  # fmt: skip
    document: dict[str, Any] = {
        "schema_version": 1, "name": "Simple", "universe": ["ACME"], "timeframe": "1m",
        "data": {"source": "sample", "prices": "raw"}, "limits": {"max_entries_per_day": 5}, "sets": [one],
    }  # fmt: skip
    for name, value in changes.items():
        inside = name in one or name == "adjustments"
        (one if inside else document)[name] = value
    return document


class _Indicators:
    def __init__(self) -> None:
        self.registry = Registry(BUILT_IN)

    async def info(self, name: str, version: str | None = None) -> IndicatorInfo:
        i = self.registry.get(name)
        return IndicatorInfo(i.name, i.version, i.title, i.space, i.outputs, i.warmup_bars, custom=False)

    async def compute_many(self, name: str, parameters: Any, series: Any, **_: object) -> list[Any]:
        return [self.registry.compute(name, parameters, bars) for bars in series]


class _NoMeasures:
    names: frozenset[str] = frozenset()

    async def read(self, *_: object) -> dict[Any, Measure]:
        return {}


class _NoEvents:
    async def next(self, instrument_id: UUID, kind: str, as_of: datetime) -> str:
        return "none"


class _Symbols:
    async def from_symbol(self, source: Source, symbol: str, as_of: datetime) -> Instrument:
        return next(item for item in ITEMS.values() if item.symbol == symbol)


class MemoryBars:
    def __init__(self) -> None:
        self.bars: dict[UUID, list[Bar]] = defaultdict(list)

    async def recent(
        self,
        ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        prices: str,
        count: int,
        *,
        as_of: datetime,
    ) -> list[View]:
        return [
            View(
                i,
                as_of,
                Bars.of([b for b in self.bars[i] if b.available_at <= as_of][-count:]),
                source,
                prices,
            )
            for i in ids
        ]


class OptionPrices:
    def __init__(self) -> None:
        self.found: list[OptionQuote] = []

    async def quotes(self, underlying_id: UUID, as_of: datetime) -> Sequence[OptionQuote]:
        return self.found


class MemoryStrategies:
    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.bars, self.options, self.log = MemoryBars(), OptionPrices(), ActionsInMemory()
        indicators: Any = _Indicators()
        self.compiler = Compiler(indicators, _NoMeasures(), _Symbols())  # type: ignore[arg-type]
        evaluator = Evaluator(indicators, _NoMeasures(), _NoEvents())  # type: ignore[arg-type]
        self.runner = StrategyRunner(evaluator, self.bars, self.options, self.log)
        self.documents: dict[UUID, dict[str, Any]] = {}
        self.items: dict[UUID, Deployment] = {}
        self.broken: set[UUID] = set()

    async def ready(self, version_id: UUID, values: Mapping[str, object]) -> Ready:
        if version_id in self.broken:
            raise RuntimeError("broken")
        document, ids = await self.compiler.fix(read(self.documents[version_id]), NOW)
        return await self.compiler.compile(document, ids, values)

    async def step(
        self, run: Run, moment: Moment, values: Mapping[str, object] | None = None
    ) -> tuple[tuple[Action, ...], tuple[str, ...]]:
        return await self.runner.step(run, await self.ready(run.version_id, values or {}), moment)

    async def deployments(self, account_id: UUID, *, active: bool = False) -> list[Deployment]:
        return [i for i in self.items.values() if not active or i.stage is not Stage.STOPPED]

    async def set_stage(self, deployment_id: UUID, new: Stage, reason: str) -> Deployment:
        old = self.items[deployment_id]
        self.items[deployment_id] = replace(old, stage=new, reason=reason, changed_at=self.clock.now())
        return self.items[deployment_id]


class Level:
    def __init__(self) -> None:
        self.now = Emergency.NONE

    async def level(self, account_id: UUID) -> Emergency:
        return self.now


class Watched:
    def __init__(self) -> None:
        self.ids: set[UUID] = set()
        self.fills: list[tuple[Any, ...]] = []

    async def watch(self, instrument_ids: Collection[UUID]) -> None:
        self.ids |= set(instrument_ids)

    async def record_fill(self, *given: Any) -> None:
        self.fills.append(given)


class Floor(Desk):
    """One account with strategies. `minute` lets one minute pass."""

    def __init__(self, *, cash: int = 120_000) -> None:
        self.level, self.watched = Level(), Watched()
        super().__init__(cash=cash)
        self.strategies = MemoryStrategies(self.clock)
        self.wake()

    def wake(self) -> None:
        """A new process: only what was saved is still known."""
        self.restart()
        order, risk = limits()
        self.engine = Engine(
            EngineParts(
                self.strategies, self.strategies.log, self.orders, LedgerTrades(self.books), self.books,
                self.market, self.level, OrderPlanner(SizingService(), self.market, order, risk), CALENDAR,
                self.clock, timedelta(seconds=5), self.watched, self.watched,
            )
        )  # fmt: skip

    def deploy(self, document: dict[str, Any], *, version: UUID = STRATEGY, capital: int = 100_000) -> UUID:
        self.strategies.documents[version] = document
        now = self.clock.now()
        item = Deployment(
            uuid4(), version, ACCOUNT, Mode.PAPER, D(capital), {}, Stage.RUNNING, "", ACCOUNT, now, now
        )
        self.strategies.items[item.id] = item
        return item.id

    async def show(self, item: Instrument, middle: str, size: int = 10_000) -> None:
        """One finished minute at this price, and a quote."""
        now, price = self.clock.now(), D(middle)
        self.strategies.bars.bars[item.id].append(
            Bar(item.id, now - MINUTE, now, now, price, price, price, price, D(1000))
        )
        await self.price(item, middle, size)

    async def minute(self, acme: str, *, size: int = 10_000, other: str = "50") -> list[Turn]:
        self.clock.advance(MINUTE)
        await self.show(ACME, acme, size)
        await self.show(OTHER, other)
        return await self.look()

    async def seconds(self, count: int, acme: str, *, size: int = 10_000) -> list[Turn]:
        """Only the quote changes."""
        self.clock.advance(count * SECOND)
        await self.price(ACME, acme, size)
        await self.price(OTHER, "50")
        return await self.look()

    async def look(self) -> list[Turn]:
        await self.hear()
        found = await self.engine.cycle(ACCOUNT)
        await self.hear()
        return found

    async def all(self) -> list[SavedOrder]:
        return await self.store.of_strategy(ACCOUNT, STRATEGY, 100)

    async def states(self) -> list[tuple[str, OrderState]]:
        return [(order.intent.purpose, order.state) for order in await self.all()]
