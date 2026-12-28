"""Research. Start it with: python -m quantdesk.apps.research

It takes one wish after the other from the queue. The trading loop, risk, sizing and orders are the same as in
the trader. Only the clock, the prices and the memory are different.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from quantdesk.apps.scheduler import Job, common_jobs, start
from quantdesk.apps.wiring import Container, LedgerTrades
from quantdesk.backtest.errors import BacktestError
from quantdesk.backtest.models import Past
from quantdesk.backtest.ports import Line, Machine, Material, Room
from quantdesk.backtest.service import MOST_BARS, BacktestWorker, PastTerms
from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import OrderIntent, Side, Timeframe, TradingCalendar
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.costs.service import CostService
from quantdesk.execution.engine import Engine, EngineParts
from quantdesk.execution.models import Span
from quantdesk.execution.service import OrderPlanner
from quantdesk.history.models import Adjustment, Series
from quantdesk.indicators.models import Bars, IndicatorInfo, Values
from quantdesk.indicators.ports import IndicatorReader
from quantdesk.market_events.models import MarketEvent
from quantdesk.ml.service import ModelWorker
from quantdesk.notifications.models import Notice, Severity
from quantdesk.optimize.service import OptimizeWorker
from quantdesk.orders.repository import OrdersInMemory
from quantdesk.orders.service import OrderParts, OrderService
from quantdesk.risk.models import Facts, units_of
from quantdesk.risk.repository import DecisionsInMemory
from quantdesk.risk.service import RiskEngine, RiskService
from quantdesk.scanner.conditions import Condition, ConditionEngine, MeasureValue, View
from quantdesk.scanner.ports import MeasureReader
from quantdesk.sizing.models import ShareOfEquity
from quantdesk.sizing.service import SizingService
from quantdesk.slippage.models import START_K, room_for
from quantdesk.strategies.evaluator import Evaluator
from quantdesk.strategies.models import Action, Deployment, Emergency, Moment, OptionQuote, Ready, Run, Stage
from quantdesk.strategies.ports import EventDates
from quantdesk.strategies.repository import ActionsInMemory
from quantdesk.strategies.service import StrategyRunner
from quantdesk.validation.service import ValidationWorker
from quantdesk.volatility.models import Measure

_NEW_YORK = ZoneInfo("America/New_York")
_MONTH = timedelta(days=30)
_DAYS_BEFORE = 45
"""So that the volume and volatility of the last 21 trading days are known on the first day."""
_KEPT = 5_000
_SECOND = timedelta(seconds=1)
_MINUTE = timedelta(minutes=1)


# ---- what the loop sees ----


class PastBars:
    """Gives the same object until the next bar is finished, so nothing is worked out twice."""

    def __init__(self, past: Past) -> None:
        self._past = past
        self._kept: dict[UUID, tuple[float, Bars]] = {}

    async def recent(
        self,
        instrument_ids: Sequence[UUID],
        timeframe: Timeframe,
        source: str,
        prices: str,
        count: int,
        *,
        as_of: datetime,
    ) -> list[View]:
        found = []
        for key in instrument_ids:
            line = self._past.known(key, as_of, count)
            newest = float(line.start[-1]) if len(line.start) else 0.0
            if key not in self._kept or self._kept[key][0] != newest:
                self._kept[key] = (
                    newest,
                    Bars(line.start, line.open, line.high, line.low, line.close, line.volume),
                )
            bars, behind = self._kept[key][1], self._past.behind(key, as_of)
            found.append(View(key, as_of, bars, source, prices, behind))
        return found


class KeptIndicators:
    """An indicator of the same bars is the same."""

    def __init__(self, indicators: IndicatorReader) -> None:
        self._indicators = indicators
        self._kept: dict[tuple[object, ...], tuple[Bars, Values]] = {}

    async def info(self, name: str, version: str | None = None) -> IndicatorInfo:
        return await self._indicators.info(name, version)

    async def compute(
        self, name: str, parameters: Mapping[str, object], bars: Bars, *, version: str | None = None
    ) -> Values:
        (found,) = await self.compute_many(name, parameters, [bars], version=version)
        return found

    async def compute_many(
        self,
        name: str,
        parameters: Mapping[str, object],
        series: Sequence[Bars],
        *,
        version: str | None = None,
    ) -> list[Values]:
        base = (name, version, tuple(sorted((key, str(value)) for key, value in parameters.items())))
        keys = [(*base, id(bars)) for bars in series]
        new = [place for place, key in enumerate(keys) if key not in self._kept]
        if len(self._kept) > _KEPT:
            self._kept.clear()
            new = list(range(len(keys)))
        if new:
            wanted = [series[place] for place in new]
            values = await self._indicators.compute_many(name, parameters, wanted, version=version)
            for place, found in zip(new, values, strict=True):
                # The bars are kept too, so that no other object can get the same id.
                self._kept[keys[place]] = series[place], found
        return [self._kept[key][1] for key in keys]


class KeptMeasures:
    """An analysis is asked for once for each finished bar."""

    def __init__(self, measures: MeasureReader) -> None:
        self._measures = measures
        self._kept: dict[UUID, tuple[object, Mapping[MeasureValue, Measure]]] = {}

    @property
    def names(self) -> frozenset[str]:
        return self._measures.names

    async def read(
        self, instrument_id: UUID, wanted: Collection[MeasureValue], view: View
    ) -> Mapping[MeasureValue, Measure]:
        newest = float(view.bars.time[-1]) if len(view.bars) else None
        old_time, old = self._kept.get(instrument_id, (None, {}))
        known = dict(old) if old_time == newest else {}
        missing = [item for item in wanted if item not in known]
        if missing:
            known |= await self._measures.read(instrument_id, missing, view)
        self._kept[instrument_id] = newest, known
        return {item: known[item] for item in wanted if item in known}


class PastFacts:
    """What risk and sizing need to know of the market at a past moment."""

    def __init__(self, room: Room, limits: OrderLimits, costs: CostService) -> None:
        self._room = room
        self._most = limits.max_share_of_daily_volume
        self._terms = PastTerms(room.setup, room.past, costs)

    async def facts(self, instrument_ids: Collection[UUID], as_of: datetime) -> Mapping[UUID, Facts]:
        found = {}
        for key in instrument_ids:
            quote, item = self._room.shown.get(key), self._room.items.get(key)
            if quote is None or item is None:
                continue
            daily = self._room.past.daily(key, as_of)
            times = self._room.setup.cost_multiple
            room = room_for(daily.volatility, self._most, START_K * times)
            found[key] = Facts(item, quote.bid, quote.ask, quote.quoted_at, daily.volume, room=room)
        return found

    async def daily_volatility(self, instrument_id: UUID, as_of: datetime) -> Decimal | None:
        return self._room.past.daily(instrument_id, as_of).volatility

    async def usual_volume(self, instrument_id: UUID, as_of: datetime) -> Sequence[Span]:
        if self._room.past.timeframe in {Timeframe.D1, Timeframe.H1}:
            return []
        midnight = datetime.combine(as_of.astimezone(_NEW_YORK), time(), _NEW_YORK)
        return [
            Span(bar.start, bar.end, bar.volume)
            for bar in self._room.past.between(instrument_id, midnight - _MONTH, midnight)
        ]

    async def fees_per_unit(self, intent: OrderIntent, as_of: datetime) -> Decimal | None:
        total = Decimal(0)
        for leg in intent.legs:
            item, price = self._room.items[leg.instrument_id], abs(intent.limit_price or Decimal(0))
            total += await self._terms.fees(item, leg.side, leg.quantity, price, as_of) or Decimal(0)
        return total / units_of(intent.legs)


class PastStrategies:
    """One version. Its rules are compiled once, because nothing can change during a test."""

    def __init__(self, room: Room, runner: StrategyRunner) -> None:
        self._ready = room.ready
        self._clock = room.clock
        self._runner = runner
        self.item = room.deployment

    async def ready(self, version_id: UUID, values: Mapping[str, object]) -> Ready:
        return self._ready

    async def step(
        self, run: Run, moment: Moment, values: Mapping[str, object] | None = None
    ) -> tuple[tuple[Action, ...], tuple[str, ...]]:
        return await self._runner.step(run, self._ready, moment)

    async def deployments(self, account_id: UUID, *, active: bool = False) -> list[Deployment]:
        return [] if active and self.item.stage is Stage.STOPPED else [self.item]

    async def set_stage(self, deployment_id: UUID, new: Stage, reason: str) -> Deployment:
        self.item = replace(self.item, stage=new, reason=reason, changed_at=self._clock.now())
        return self.item


class _Calm:
    """A backtest has no emergency, no person who stops it and no option prices."""

    async def level(self, account_id: UUID) -> Emergency:
        return Emergency.NONE

    async def blocks(self, account_id: UUID) -> tuple[str, ...]:
        return ()

    async def stops(self, account_id: UUID) -> str:
        return ""

    async def quotes(self, underlying_id: UUID, as_of: datetime) -> Sequence[OptionQuote]:
        return []


class Restrictions(Protocol):
    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]: ...


# ---- the parts of one test ----


class PastMaker:
    def __init__(
        self,
        order: OrderLimits,
        risk: RiskLimits,
        costs: CostService,
        indicators: IndicatorReader,
        measures: MeasureReader,
        events: EventDates,
        restrictions: Restrictions,
        calendar: TradingCalendar,
    ) -> None:
        self._order = order
        self._risk = risk
        self.costs = costs
        self._indicators = indicators
        self._measures = measures
        self._events = events
        self._restrictions = restrictions
        self._calendar = calendar

    def machine(self, room: Room) -> Machine:
        log, calm, clock = ActionsInMemory(), _Calm(), room.clock
        facts = PastFacts(room, self._order, self.costs)
        evaluator = Evaluator(KeptIndicators(self._indicators), KeptMeasures(self._measures), self._events)
        strategies = PastStrategies(room, StrategyRunner(evaluator, PastBars(room.past), calm, log))
        engine = RiskEngine(self._order, self._risk)
        risk = RiskService(engine, DecisionsInMemory(), self._restrictions, clock)
        orders = OrderService(
            OrderParts(
                OrdersInMemory(), room.brokers, risk, room.books, facts, calm, clock,
                ask_owner=lambda _: False,
            )
        )  # fmt: skip
        planner = OrderPlanner(SizingService(), facts, self._order, self._risk)
        age = timedelta(seconds=self._order.max_price_age_seconds)
        loop = Engine(
            EngineParts(
                strategies, log, orders, LedgerTrades(room.books), room.books, facts, calm, planner,
                self._calendar, clock, age,
            )
        )  # fmt: skip
        run = room.deployment.run
        return Machine(loop, orders, lambda: log.all(run), lambda: strategies.item)

    async def bars_needed(self, ready: Ready) -> int:
        return await Evaluator(self._indicators, self._measures, self._events).bars_needed(ready)

    async def signals(self, ready: Ready, past: Past, instrument_id: UUID) -> tuple[Line, Line]:
        (one,), line = ready.sets, past.columns[instrument_id]
        bars = Bars(line.start, line.open, line.high, line.low, line.close, line.volume)
        data, now = ready.document.data, datetime.fromtimestamp(float(line.start[-1]), UTC)
        view = View(instrument_id, now, bars, data.source, data.prices)
        engine = ConditionEngine(self._indicators, self._measures)

        async def answers(condition: Condition) -> Line:
            try:
                return await engine.over_time(condition, view)
            except AppError as error:
                raise BacktestError(error.message) from error

        return await answers(one.entry), await answers(one.exit)

    def share(self, ready: Ready) -> Decimal:
        """The size without costs, but not above the owner's limits."""
        (one,) = ready.sets
        if not isinstance(one.sizing, ShareOfEquity):
            raise BacktestError("The fast version needs the size share_of_equity.")
        (leg,) = one.rule.legs
        if leg.side is Side.SELL and one.rule.stop_loss_pct is None:
            raise BacktestError("The loss of a short sale without a stop has no end, so it is refused.")
        lost = Decimal(str(one.rule.stop_loss_pct or 1))
        most = (
            self._order.max_loss_per_trade / lost,
            self._order.max_order_value,
            self._risk.portfolio.max_position,
        )
        return min(one.sizing.share, *most)


# ---- saved prices ----


class SavedPrices:
    def __init__(self, container: Container) -> None:
        self._history = container.history
        self._instruments = container.instruments
        self._events = container.market_events
        self._calendar = container.calendar
        self._clock = container.clock

    async def load(self, ready: Ready, start: date, end: date, bars_before: int) -> Material:
        data, timeframe, now = ready.document.data, ready.timeframe, self._clock.now()
        first = self._first_day(timeframe, start, bars_before)
        last = datetime.combine(end + timedelta(days=1), time(), _NEW_YORK)
        sessions = self._calendar.sessions(first, last)
        expected = sum(len(session.bar_times(timeframe)) for session in sessions) * len(ready.instrument_ids)
        if expected > MOST_BARS:
            raise BacktestError(
                f"This test needs more than {MOST_BARS:,} bars. Choose fewer days or longer bars."
            )
        items = await self._instruments.get_many(ready.instrument_ids, now)
        adjustment, notes, bars = Adjustment(data.prices), [], {}
        if adjustment is Adjustment.RAW:
            await self._refuse_splits(ready.instrument_ids, first, last, now)
        else:
            notes.append("The adjusted prices are as known today. Later splits and dividends changed them.")
        for key in ready.instrument_ids:
            series = Series(key, timeframe, data.source, adjustment)
            found = await self._history.bars(series, first, last, as_of=now)
            bars[key] = found.bars
            begins, name = found.bars[0].start, items[key].symbol
            early = sum(len(s.bar_times(timeframe)) for s in sessions if s.closes <= begins)
            if early:
                day = begins.astimezone(_NEW_YORK).date()
                notes.append(
                    f"{name}: the prices begin on {day}. Older ones would help the indicators at the start."
                )
            if found.missing > early:
                notes.append(f"{name}: {found.missing - early} bars are missing.")
        return Material(items, Past(timeframe, bars, self._calendar), tuple(notes))

    def _first_day(self, timeframe: Timeframe, start: date, bars_before: int) -> datetime:
        begin = datetime.combine(start, time(), _NEW_YORK)
        a_day = len(self._calendar.next_session(begin - timedelta(days=10)).bar_times(timeframe))
        days = bars_before // a_day * 3 // 2 + _DAYS_BEFORE
        return begin - timedelta(days=days)

    async def _refuse_splits(
        self, ids: Sequence[UUID], first: datetime, last: datetime, now: datetime
    ) -> None:
        if await self._events.splits_of_many(sorted(ids), first, last, as_of=now):
            raise BacktestError(
                "There was a split in this time, and the raw prices jump there.",
                action="Use a strategy with prices that are adjusted for splits.",
            )


# ---- the process ----


def past_maker(container: Container) -> PastMaker:
    settings = container.settings
    return PastMaker(
        settings.order_limits, settings.risk_limits, container.costs, container.indicators,
        container.measures, container.strategy_events, container.market_events, container.calendar,
    )  # fmt: skip


def backtest_worker(container: Container) -> BacktestWorker:
    return BacktestWorker(
        container.backtests, SavedPrices(container), past_maker(container), container.calendar
    )


async def check_models(container: Container) -> None:
    """Once a day. A strategy that uses a stopped model opens nothing new, and its owner is told."""
    for model in await container.model_watch.look():
        await container.notifications.raise_alert(
            Notice(
                Severity.HIGH,
                ErrorCode.MODEL_DRIFT,
                f"Model {model.number} is not used any more",
                f"{model.reason} It gives no signal now. Strategies that use it open nothing new.",
            )
        )


def research_jobs(container: Container) -> list[Job]:
    tester = backtest_worker(container)
    checks = ValidationWorker(container.validations, tester)
    searches = OptimizeWorker(container.optimizations, tester)
    learner = ModelWorker(container.model_parts)
    return [
        *common_jobs(container, "research"),
        Job("backtests", _SECOND, tester.run_next, limit=None),
        Job("validations", _SECOND, checks.run_next, limit=None),
        Job("optimizations", _SECOND, searches.run_next, limit=None),
        Job("models", _SECOND, learner.run_next, limit=None),
        Job(
            "model check",
            _MINUTE,
            lambda: container.operations.run_daily("model check", lambda: check_models(container)),
            limit=timedelta(hours=1),
        ),
    ]


if __name__ == "__main__":
    start("research", research_jobs)
