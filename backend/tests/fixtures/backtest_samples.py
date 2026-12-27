"""Made-up prices and a backtest without a database."""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from math import sin
from typing import Any
from uuid import UUID, uuid4

import numpy as np
from engine_samples import _Indicators, _NoEvents, _NoMeasures, _Symbols
from order_samples import ACME, ITEMS, NoLimitsToday
from risk_samples import limits

from quantdesk.apps.research import PastMaker
from quantdesk.backtest.models import Kind, Past, Result, Setup
from quantdesk.backtest.service import Job, Simulation, make_job, quick_look
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.costs.service import CostService
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.strategies.compiler import Compiler
from quantdesk.strategies.schema import read

CALENDAR = UsCalendar()
BEGIN = datetime.fromisoformat("2025-01-02T00:00:00+00:00")
CLOSE = {"price": "close"}


def average(period: int) -> dict[str, object]:
    return {"indicator": "sma", "period": period}


def day_bars(
    closes: Sequence[float], item: UUID = ACME.id, volume: int = 10**7, wide: float = 0.5
) -> list[Bar]:
    """One bar a day. Each opens a little away from the close before it."""
    found, before = [], closes[0]
    sessions = CALENDAR.sessions(BEGIN, BEGIN + timedelta(days=3 * len(closes) // 2 + 20))
    for number, (session, close) in enumerate(zip(sessions, closes, strict=False)):
        first = round(before + 0.2 * sin(number), 2)
        high, low = max(first, close) + wide, min(first, close) - wide
        one, two, three, four = (D(str(round(value, 2))) for value in (first, high, low, close))
        found.append(
            Bar(item, session.opens, session.closes, session.closes, one, two, three, four, D(volume))
        )
        before = close
    return found


def waves(count: int = 160) -> list[float]:
    return [round(100 + 6 * sin(i / 7) + 0.03 * i, 2) for i in range(count)]


def noise(count: int, seed: int, move: float = 0.01) -> list[float]:
    steps = np.random.default_rng(seed).normal(0, move, count)
    return [round(float(value), 2) for value in 100 * np.exp(np.cumsum(steps))]


def maker(**changes: Any) -> PastMaker:
    indicators: Any = _Indicators()
    measures: Any = _NoMeasures()
    events: Any = _NoEvents()
    order, risk = limits(**changes)
    return PastMaker(order, risk, CostService.load(), indicators, measures, events, NoLimitsToday(), CALENDAR)


async def prepared(
    document: dict[str, Any], bars: Mapping[UUID, Sequence[Bar]], first: int = 40, **changes: Any
) -> tuple[Job, PastMaker]:
    """The test begins at bar number `first`. The bars before it are only known."""
    indicators: Any = _Indicators()
    measures: Any = _NoMeasures()
    compiler = Compiler(indicators, measures, _Symbols())  # type: ignore[arg-type]
    fixed, ids = await compiler.fix(read(document), BEGIN)
    one = next(iter(bars.values()))
    values: dict[str, Any] = {
        "version_id": uuid4(), "values": {}, "start": one[first].start.date(), "end": date(2030, 1, 1),
        "cash": D(100_000), "cost_multiple": D(1),
    } | changes  # fmt: skip
    setup = Setup(**values)
    ready = await compiler.compile(fixed, ids, setup.values)
    past = Past(Timeframe(document["timeframe"]), {key: tuple(line) for key, line in bars.items()}, CALENDAR)
    return make_job(setup, ready, {key: ITEMS[key] for key in bars}, past, CALENDAR), maker()


async def nobody(_: float) -> None:
    """Nobody wants to know how far it is."""


async def play(
    document: dict[str, Any],
    bars: Mapping[UUID, Sequence[Bar]] | Sequence[Bar],
    first: int = 40,
    **changes: Any,
) -> Result:
    if not isinstance(bars, Mapping):
        bars = {bars[0].instrument_id: bars}
    job, made = await prepared(document, bars, first, **changes)
    if job.setup.kind is Kind.FAST:
        return await quick_look(job, made)
    return await Simulation(job, made).run(nobody)
