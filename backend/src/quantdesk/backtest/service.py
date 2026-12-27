"""Plays past prices to the loop of paper trading, and keeps the wishes for tests in order.

A bar shows only four prices, so three things are choices (all mine): a waiting order meets the open of the
next bar; if a position has a stop or a target, the worse end of the bar comes first; and one bar can fill at
most a tenth of its volume.
"""

import asyncio
import hashlib
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import ceil
from time import monotonic
from uuid import UUID

import numpy as np

from quantdesk.backtest.errors import BacktestError
from quantdesk.backtest.models import (
    Asked,
    Backtest,
    FillLine,
    Kind,
    Past,
    Result,
    Setup,
    State,
    TradeLine,
    in_new_york,
)
from quantdesk.backtest.ports import (
    Guard,
    Library,
    Machine,
    Maker,
    Room,
    Store,
    Take,
    Tell,
    Trials,
    Versions,
)
from quantdesk.backtest.vectorised import Prices, quick
from quantdesk.brokers.adapters.simulated import InMemory, SimulatedBroker
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.clock import Clock, SimulatedClock
from quantdesk.core.domain import Bar, Mode, Quote, Side, TradingCalendar
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.costs.service import CostService
from quantdesk.instruments.models import Instrument
from quantdesk.orders.models import SavedOrder
from quantdesk.performance.metrics import measure
from quantdesk.performance.models import DayValue, Metrics, Trade
from quantdesk.performance.trades import find_trades, summarise
from quantdesk.portfolio import ledger
from quantdesk.portfolio.models import Account, Details, Holder, Mark
from quantdesk.portfolio.service import BooksInMemory
from quantdesk.slippage.models import START_K, Market, SquareRootImpact, expected_price
from quantdesk.strategies.models import Deployment, Ready, Stage
from quantdesk.strategies.schema import OptionLeg, SharesLeg

_LOGGER = logging.getLogger(__name__)
_ZERO = Decimal(0)
MOST_BARS = 500_000
"""In one test, for all instruments together."""
_PART_OF_VOLUME = Decimal("0.1")
_STEP = 0.005
"""Between two looks inside a bar the price moves at most this much."""
_TURN = timedelta(seconds=5)
"""The loop looks at the rules this often."""
_WAITS = (_TURN, _TURN, _TURN, timedelta(seconds=50))
"""After the last one, an order that was not filled is taken back."""
_LAST_LOOK = _TURN
"""Before the end of a bar, so that the next look is the open of the next bar."""
_SPLIT_LOOKS = 200
_FASTEST, _SLOWEST = timedelta(seconds=10), timedelta(seconds=60)
_MOST_REASONS = 50
_TELL_EVERY = 1.0
_OWN_MEASURES = ("position_", "strategy_")
"""These follow the price itself, so they are looked at inside a bar too."""


@dataclass(frozen=True, slots=True)
class Job:
    """A wish with everything that is needed to fulfil it."""

    setup: Setup
    ready: Ready
    items: Mapping[UUID, Instrument]
    past: Past
    calendar: TradingCalendar
    bars: Mapping[UUID, tuple[Bar, ...]]
    """Only those inside the days of the test."""
    notes: tuple[str, ...]


def make_job(
    setup: Setup,
    ready: Ready,
    items: Mapping[UUID, Instrument],
    past: Past,
    calendar: TradingCalendar,
    notes: Sequence[str] = (),
) -> Job:
    if any(isinstance(leg, OptionLeg) for one in ready.sets for leg in one.rule.legs):
        raise BacktestError("The past prices of options are not saved, so options cannot be tested.")
    bars = {
        key: tuple(bar for bar in line if setup.start <= in_new_york(bar.start) <= setup.end)
        for key, line in past.bars.items()
    }
    empty = [items[key].symbol for key, line in bars.items() if not line]
    if empty:
        raise BacktestError(f"There are no prices for {', '.join(empty)} on these days.")
    if sum(map(len, bars.values())) > MOST_BARS:
        raise BacktestError(f"This test has more than {MOST_BARS:,} bars. Choose fewer days or longer bars.")
    return Job(setup, ready, items, past, calendar, bars, tuple(notes))


# ---- what an order costs ----


class PastTerms:
    """The spread, the effect of the size and the fees, each as often as the test wants."""

    def __init__(self, setup: Setup, past: Past, costs: CostService) -> None:
        self._setup = setup
        self._past = past
        self.costs = costs
        self.guessed: set[str] = set()

    def shown(self, item: Instrument, price: Decimal, size: Decimal, at: datetime) -> Quote:
        half = price * self._setup.spread * self._setup.cost_multiple / 2
        tick = item.tick_size
        bid = max(((price - half) / tick).to_integral_value(ROUND_FLOOR) * tick, tick) if half else price
        ask = ((price + half) / tick).to_integral_value(ROUND_CEILING) * tick if half else price
        return Quote(item.id, bid, ask, size, size, at, at)

    async def price(self, item: Instrument, side: Side, quantity: Decimal, quote: Quote) -> Decimal | None:
        shown = quote.ask if side is Side.BUY else quote.bid
        known = self._past.daily(item.id, quote.quoted_at)
        if not self._setup.cost_multiple or not known.volume or known.volatility is None:
            return shown
        model = SquareRootImpact(START_K * self._setup.cost_multiple)
        market = Market(quote.bid, quote.ask, known.volume, known.volatility)
        return expected_price(model, side, quantity, market, item.tick_size)

    async def fees(
        self, item: Instrument, side: Side, quantity: Decimal, price: Decimal, at: datetime
    ) -> Decimal | None:
        if not self._setup.cost_multiple:
            return _ZERO
        found = self.costs.order(self._setup.price_list, item, side, quantity, price, in_new_york(at))
        self.guessed.update(found.guessed)
        return self.costs.total([found]) * self._setup.cost_multiple


class _Items:
    def __init__(self, items: Mapping[UUID, Instrument]) -> None:
        self._items = items

    async def get(self, instrument_id: UUID) -> Instrument:
        return self._items[instrument_id]

    async def symbol(self, instrument_id: UUID) -> str:
        return self._items[instrument_id].symbol

    async def find(self, symbol: str) -> Instrument | None:
        return next((item for item in self._items.values() if item.symbol == symbol), None)


class _OneBroker:
    def __init__(self, broker: BrokerPort) -> None:
        self._broker = broker

    async def of(self, account_id: UUID) -> BrokerPort:
        return self._broker


# ---- the event version ----


@dataclass(slots=True)
class _Tally:
    slippage: Decimal = _ZERO
    borrowing: Decimal = _ZERO
    refused: Counter[str] = field(default_factory=Counter)


class Simulation:
    """One account from the first day of the test to the last."""

    def __init__(self, job: Job, maker: Maker) -> None:
        self._job = job
        setup = job.setup
        self._groups = _by_start(job.bars)
        begin = min(self._groups) - timedelta(days=1)
        self._clock = SimulatedClock(begin)
        self._account = new_id()
        self._shown: dict[UUID, Quote] = {}
        self._used: dict[UUID, Decimal] = {}
        self._size: dict[UUID, Decimal] = {}
        self._terms = PastTerms(setup, job.past, maker.costs)
        account = Account(self._account, "Backtest", Mode.BACKTEST, begin)
        self._books = BooksInMemory(account, self._clock, job.items, self._marks)
        self._books.add(ledger.deposit(setup.cash, Details(begin, "start", "backtest")))
        self._broker = SimulatedBroker(
            self._account, self._clock, _Items(job.items), InMemory(setup.cash), self._terms
        )
        deployment = Deployment(
            new_id(), setup.version_id, self._account, Mode.BACKTEST, setup.cash, setup.values,
            Stage.RUNNING, "", self._account, begin, begin,
        )  # fmt: skip
        self._machine: Machine = maker.machine(
            Room(
                setup, job.ready, job.items, job.past, deployment, self._clock, self._books,
                _OneBroker(self._broker), self._shown,
            )
        )  # fmt: skip
        self._heard = 0
        self._tally = _Tally()
        self._inside = _looks_inside(job.ready)
        self._reasons: set[str] = set()

    def _marks(self) -> dict[UUID, Mark]:
        return {key: Mark(quote.middle, quote.quoted_at) for key, quote in self._shown.items()}

    async def run(self, tell: Tell) -> Result:
        await self._books.save_value()
        await self._machine.orders.reconcile(self._account)
        starts, told = sorted(self._groups), monotonic()
        for number, start in enumerate(starts):
            bars = self._groups[start]
            if not number or in_new_york(starts[number - 1]) != in_new_york(start):
                if number:
                    await self._borrow(starts[number - 1], start)
                self._clock.move_to(max(start, self._clock.now()))
            await self._bar(bars)
            is_last = number + 1 == len(starts)
            if is_last or in_new_york(starts[number + 1]) != in_new_york(start):
                await self._close_day(bars)
            if monotonic() - told > _TELL_EVERY:
                told = monotonic()
                await tell(number / len(starts))
                await asyncio.sleep(0)
        return await self._result()

    # ---- one bar ----

    async def _bar(self, bars: Sequence[Bar]) -> None:
        self._reasons = set()
        end = min(bar.end for bar in bars) - _LAST_LOOK
        self._clock.move_to(max(bars[0].start, self._clock.now()))
        self._used = {}
        self._size = {
            bar.instrument_id: (bar.volume * _PART_OF_VOLUME).to_integral_value(ROUND_FLOOR) for bar in bars
        }
        opens = {bar.instrument_id: bar.open for bar in bars}
        await self._look(opens)
        for wait in _WAITS:
            if not await self._waiting() or self._clock.now() + wait > end:
                break
            self._clock.advance(wait)
            await self._look(opens)
        inside = self._inside and bool(await self._books.lots(self._account))
        if inside or await self._parts():
            await self._walk(bars, end)
        for bar in bars:
            self._show(bar.instrument_id, bar.close)
        self._tally.refused.update(self._reasons)

    async def _walk(self, bars: Sequence[Bar], end: datetime) -> None:
        """From the open to the worse end, to the other end, and to the close, each in the same time."""
        lots = {
            holder.instrument_id: lot.quantity
            for holder, lot in (await self._books.lots(self._account)).items()
        }
        paths = {bar.instrument_id: _path(bar, lots.get(bar.instrument_id, _ZERO)) for bar in bars}
        begin = self._clock.now()
        third = (end - begin) // 3
        if third < _TURN:
            return
        for part in range(3):
            far = max(abs(float(p[part + 1] / p[part]) - 1) for p in paths.values())
            count = min(max(ceil(far / _STEP), 1), third // _TURN)
            place, goal = begin + third * part, begin + third * (part + 1)
            for step in range(1, count + 1):
                await self._to(place + third * step / count, place, goal, part, paths)
                if not await self._books.lots(self._account) and not await self._parts():
                    return

    async def _to(
        self,
        target: datetime,
        begin: datetime,
        goal: datetime,
        part: int,
        paths: Mapping[UUID, Sequence[Decimal]],
    ) -> None:
        """Go to this moment. While an order waits or an entry comes in parts, look more often on the way."""

        def prices() -> dict[UUID, Decimal]:
            share = Decimal(str((self._clock.now() - begin) / (goal - begin)))
            found = {}
            for key, p in paths.items():
                tick = self._job.items[key].tick_size
                now = p[part] + (p[part + 1] - p[part]) * share
                found[key] = max((now / tick).to_integral_value() * tick, tick)
            return found

        while (now := self._clock.now()) < target:
            pause = left_over = target - now
            if await self._waiting():
                pause = min(pause, _TURN)
            elif (left := await self._parts()) is not None:
                pause = min(pause, max(_FASTEST, min(_SLOWEST, left / _SPLIT_LOOKS)))
            if left_over - pause < _TURN:
                pause = left_over  # the loop would not look at a rest that is shorter than its turn
            self._clock.advance(pause)
            await self._look(prices())

    async def _look(self, prices: Mapping[UUID, Decimal]) -> None:
        """Show these prices, and let the loop look at them once."""
        for key, price in prices.items():
            self._show(key, price)
            await self._broker.on_quote(self._shown[key])
        await self._hear()
        turns = await self._machine.loop.cycle(self._account)
        if not turns and self._machine.deployment().stage is not Stage.STOPPED:
            raise RuntimeError("The trading loop did not look at the strategy. The reason is in the log.")
        for turn in turns:
            self._reasons.update(turn.notes)
        await self._hear()

    def _show(self, instrument_id: UUID, price: Decimal) -> None:
        item, at = self._job.items[instrument_id], self._clock.now()
        size = max(self._size.get(instrument_id, _ZERO) - self._used.get(instrument_id, _ZERO), _ZERO)
        self._shown[instrument_id] = self._terms.shown(item, price, size, at)

    async def _hear(self) -> None:
        self._heard, found = await self._broker.waiting(self._account, self._heard)
        for update in found:
            fill = update.fill
            if fill is not None:
                key = fill.instrument_id
                self._used[key] = self._used.get(key, _ZERO) + fill.quantity
                middle = self._shown[key].middle or fill.price
                worse = fill.price - middle if fill.side is Side.BUY else middle - fill.price
                self._tally.slippage += worse * fill.quantity * self._job.items[key].multiplier
            await self._machine.orders.handle(self._account, update)

    async def _waiting(self) -> bool:
        return bool(await self._machine.orders.open(self._account))

    async def _parts(self) -> timedelta | None:
        """How long an entry in several orders still has. None if there is none."""
        now = self._clock.now()
        orders = await self._machine.orders.of_strategy(self._account, self._job.setup.version_id)
        newest = orders[-1] if orders else None
        if newest is None or newest.part is None or now >= newest.part.ends_at:
            return None
        return newest.part.ends_at - now

    # ---- between the days ----

    async def _close_day(self, bars: Sequence[Bar]) -> None:
        self._clock.move_to(max(self._clock.now(), *(bar.end for bar in bars)))
        for bar in bars:
            self._show(bar.instrument_id, bar.close)
        await self._books.save_value()

    async def _borrow(self, last: datetime, now: datetime) -> None:
        """Shares sold short have to be borrowed for every night."""
        setup, day = self._job.setup, in_new_york(last)
        nights = (in_new_york(now) - day).days
        rate = setup.borrow_rate * setup.cost_multiple
        costs, total = self._terms.costs, _ZERO
        for holder, lot in (await self._books.lots(self._account)).items():
            price = self._shown[holder.instrument_id].middle
            if lot.quantity < 0 and price is not None and rate:
                total += costs.borrow_fee(
                    setup.price_list, -lot.quantity, price, rate, day, days=nights
                ).amount  # fmt: skip
        if total:
            details = Details(self._clock.now(), f"borrow/{day}", "backtest", reason="borrowed shares")
            self._books.add(ledger.fee(total, details))
            await self._broker.charge(total)
            self._tally.borrowing += total

    # ---- the result ----

    async def _result(self) -> Result:
        job, tally = self._job, self._tally
        orders = await self._machine.orders.of_strategy(self._account, job.setup.version_id)
        history = await self._books.history(self._account)
        trades = find_trades(history)
        days = tuple(
            DayValue(in_new_york(value.at), float(value.equity), float(value.deposits))
            for value in await self._books.values(self._account)
        )
        held = await self._books.lots(self._account)
        benchmark, line = _held(job, days)
        value = await self._books.value(self._account)
        return Result(
            metrics=measure(days),
            trades=summarise(trades),
            lines=tuple(self._line(trade) for trade in trades),
            fills=await self._fills(orders),
            days=days,
            benchmark=benchmark,
            benchmark_days=line,
            orders=len(orders),
            refused=dict(tally.refused.most_common(_MOST_REASONS)),
            fees=value.fees - tally.borrowing,
            slippage=tally.slippage,
            borrowing=tally.borrowing,
            data=_fingerprints(job),
            notes=(*job.notes, *self._notes(held)),
        )

    def _line(self, trade: Trade) -> TradeLine:
        first = trade.moments[0]
        side = Side.BUY if sum(first.held.values()) > 0 else Side.SELL
        symbols = ", ".join(sorted(self._job.items[key].symbol for key in trade.instruments))
        paid = max(abs(moment.money) for moment in trade.moments)
        return TradeLine(symbols, side, trade.opened_at, trade.closed_at, trade.result, paid, trade.fees)

    async def _fills(self, orders: Sequence[SavedOrder]) -> tuple[FillLine, ...]:
        bars = {action.id: action.step.bar_time for action in await self._machine.steps()}
        found = []
        for order in orders:
            step = order.intent.intent_id if order.intent.intent_id in bars else order.entry_id
            for fill in await self._machine.orders.fills(order.id):
                symbol = self._job.items[fill.instrument_id].symbol
                found.append(
                    FillLine(
                        fill.filled_at, bars.get(step) if step else None, symbol, fill.side,
                        fill.quantity, fill.price, fill.fees or _ZERO, order.intent.purpose,
                    )
                )  # fmt: skip
        return tuple(sorted(found, key=lambda line: line.at))

    def _notes(self, held: Collection[Holder]) -> list[str]:
        setup, found = self._job.setup, []
        stage = self._machine.deployment()
        if stage.stage is not Stage.RUNNING:
            found.append(
                f"The strategy is '{stage.stage}' since {in_new_york(stage.changed_at)}. {stage.reason}"
            )
        if held:
            found.append(f"{len(held)} positions are still open at the end, at their last price.")
        if self._terms.guessed:
            found.append("The fees of the first days are not known. The oldest known fees were used.")
        if setup.cost_multiple:
            found.append(
                f"The spread of {setup.spread:%} is an assumption, because past quotes are not saved."
            )
        if self._tally.borrowing:
            found.append(f"The yearly rate of {setup.borrow_rate:%} for borrowed shares is an assumption.")
        found.append("Dividends are left out, unless they are part of the adjusted prices.")
        return found


def _by_start(bars: Mapping[UUID, Sequence[Bar]]) -> dict[datetime, list[Bar]]:
    found: dict[datetime, list[Bar]] = {}
    for line in bars.values():
        for bar in line:
            found.setdefault(bar.start, []).append(bar)
    return found


def _path(bar: Bar, held: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    first, second = (bar.high, bar.low) if held < 0 else (bar.low, bar.high)
    return bar.open, first, second, bar.close


def _looks_inside(ready: Ready) -> bool:
    """Whether a rule follows the price itself, and not only finished bars."""
    if any(one.rule.stop_loss_pct is not None for one in ready.sets):
        return True
    conditions = [ready.universal_exit] if ready.universal_exit else []
    for one in ready.sets:
        conditions += [one.exit, *(rule.when for rule in one.adjustments)]
    return any(name in str(condition) for condition in conditions for name in _OWN_MEASURES)


def _held(job: Job, days: Sequence[DayValue]) -> tuple[Metrics, tuple[float, ...]]:
    """The same instruments in equal parts, bought at the first open and never sold."""
    cash = float(job.setup.cash)
    share, total = cash / len(job.bars), [0.0] * len(days)
    for line in job.bars.values():
        closes = {in_new_york(bar.start): float(bar.close) for bar in line}
        first, now = float(line[0].open), float(line[0].open)
        for place, value in enumerate(days):
            now = closes.get(value.day, now)
            total[place] += share * now / first
    return measure([DayValue(v.day, e, cash) for v, e in zip(days, total, strict=True)]), tuple(total)


def _fingerprints(job: Job) -> dict[str, str]:
    """Of every price that the test could see, also those before its first day."""
    found = {}
    for key, line in job.past.columns.items():
        columns = (line.start, line.open, line.high, line.low, line.close, line.volume)
        found[job.items[key].symbol] = hashlib.sha256(b"".join(c.tobytes() for c in columns)).hexdigest()
    return found


# ---- the fast version ----


async def quick_look(job: Job, maker: Maker) -> Result:
    setup, ready = job.setup, job.ready
    (one, *more), left_out = ready.sets, _left_out(ready)
    leg = one.rule.legs[0]
    if more or one.rule.sizing.get("method") != "share_of_equity" or not isinstance(leg, SharesLeg):
        raise BacktestError(
            "The fast version needs one set of rules with shares and the size share_of_equity."
        )
    starts = sorted(_by_start(job.bars))
    index = {start: place for place, start in enumerate(starts)}
    moments = np.array([start.timestamp() for start in starts])
    prices = {}
    for key, line in job.bars.items():
        entry, leave = await maker.signals(ready, job.past, key)
        known = np.searchsorted(job.past.known_at(key), moments, side="right") - 1
        opens: list[Decimal | None] = [None] * len(starts)
        closes = np.full(len(starts), np.nan)
        for bar in line:
            opens[index[bar.start]], closes[index[bar.start]] = bar.open, float(bar.close)
        prices[key] = Prices(
            job.items[key].symbol, tuple(opens), closes, _at(entry, known), _at(leave, known)
        )
    days = [in_new_york(start) for start in starts]
    look = quick(
        starts, days, prices, side=leg.side, cash=setup.cash, share=maker.share(ready),
        entries_per_day=ready.document.limits.max_entries_per_day,
    )  # fmt: skip
    cash = float(setup.cash)
    before = in_new_york(starts[0] - timedelta(days=1))
    values = [DayValue(before, cash, cash)]
    values += [
        DayValue(day, float(look.equity[place]), cash)
        for place, day in enumerate(days)
        if place + 1 == len(days) or days[place + 1] != day
    ]
    benchmark, line_of_days = _held(job, values)
    trades = [_as_trade(line) for line in look.lines]
    return Result(
        metrics=measure(values), trades=summarise(trades), lines=look.lines, fills=(), days=tuple(values),
        benchmark=benchmark, benchmark_days=line_of_days, orders=0, refused={}, fees=_ZERO, slippage=_ZERO,
        borrowing=_ZERO, data=_fingerprints(job), notes=(*job.notes, *left_out),
    )  # fmt: skip


def _at(
    line: np.ndarray[tuple[int], np.dtype[np.float64]], places: np.ndarray[tuple[int], np.dtype[np.intp]]
) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
    """The value of the newest finished bar at each moment. The same bar gives no second signal."""
    found = np.where(places >= 0, line[places], np.nan)
    return np.where(np.diff(places, prepend=-2) > 0, found, np.nan)


def _as_trade(line: TradeLine) -> Trade:
    money = line.result if line.result is not None else -line.paid
    return Trade(new_id(), None, None, line.opened_at, line.closed_at, money=money)


def _left_out(ready: Ready) -> list[str]:
    found = ["This is a fast first look without costs, orders and limits. It never counts as a test."]
    names = {
        "the stop loss": any(one.rule.stop_loss_pct is not None for one in ready.sets),
        "the adjustments": any(one.adjustments for one in ready.sets),
        "the universal exit": ready.universal_exit is not None,
        "the event rules": bool(ready.document.events),
        "entries in several orders": ready.document.execution.method != "limit",
    }
    parts = [name for name, is_there in names.items() if is_there]
    return [*found, f"Left out: {', '.join(parts)}."] if parts else found


# ---- wishes for tests ----


def is_real_test(item: Backtest, version_id: UUID) -> bool:
    """A finished test of this version by the whole loop, with costs and at least one closed trade."""
    setup, result = item.setup, item.result
    is_whole = setup.kind is Kind.EVENT and setup.cost_multiple >= 1 and setup.version_id == version_id
    return is_whole and result is not None and result.trades.trades > 0


class _StoppedError(Exception):
    """Somebody stopped this test. It never leaves this file."""


@dataclass(frozen=True, slots=True)
class BacktestParts:
    store: Store[Setup, Result]
    versions: Versions
    guard: Guard
    trials: Trials
    clock: Clock
    code_version: str
    limits_hash: str


class BacktestService:
    """People ask here. The research process does the work, one test after the other."""

    def __init__(self, parts: BacktestParts) -> None:
        self.parts = parts

    async def ask(self, setup: Setup, *, by: UUID, key: str) -> Backtest:
        """Wrong wishes are refused at once. A wish with the same key is made only once."""
        parts, now = self.parts, self.parts.clock.now()
        if setup.end >= in_new_york(now):
            raise BacktestError("The last day of a test must be over.")
        await self.ready(setup)
        item = Backtest(
            new_id(),
            setup,
            State.WAITING,
            0.0,
            "",
            parts.code_version,
            parts.limits_hash,
            by,
            now,
            None,
            None,
        )
        return await parts.store.add(item, key)

    async def ready(self, setup: Setup, *, guarded: bool = True) -> Ready:
        """The guard is asked at the wish and again before the test, because a wish can wait long."""
        ready = await self.parts.versions.ready(setup.version_id, setup.values)
        if guarded:
            await self.parts.guard.check(setup)
        return ready

    async def get(self, backtest_id: UUID) -> Backtest:
        found = await self.parts.store.get(backtest_id)
        if found is None:
            raise BacktestError("This test does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, version_id: UUID | None = None, limit: int = 50) -> list[Backtest]:
        return await self.parts.store.newest(version_id, limit)

    async def attempts(self, version_id: UUID) -> int:
        """With this strategy, in all versions. A good result among many attempts can be luck."""
        return await self.parts.trials.count(version_id)

    async def stop(self, backtest_id: UUID) -> Backtest:
        await self.get(backtest_id)
        if not await self.parts.store.stop(backtest_id, self.parts.clock.now()):
            raise BacktestError("This test has already ended.", code=ErrorCode.INPUT_WRONG_STATE)
        return await self.get(backtest_id)


async def do_next[W, R](
    store: Store[W, R], clock: Clock, code_version: str, do: Callable[[Asked[W, R], Tell], Awaitable[R]]
) -> bool:
    """Do the oldest wish that waits. False if there is none."""
    item = await store.claim(clock.now(), code_version)
    if item is None:
        return False

    async def tell(progress: float) -> None:
        if not await store.tell(item.id, progress, clock.now()):
            raise _StoppedError

    result, problem = None, ""
    try:
        result = await do(item, tell)
    except _StoppedError:
        return True
    except AppError as error:
        problem = error.message
    except Exception:
        _LOGGER.exception("research.failed", extra={"fields": {"wish": str(item.id)}})
        problem = "Something unexpected happened. The details are in the log."
    await store.finish(item.id, clock.now(), result, problem)
    return True


class BacktestWorker:
    def __init__(
        self, service: BacktestService, library: Library, maker: Maker, calendar: TradingCalendar
    ) -> None:
        self._service = service
        self._library = library
        self._maker = maker
        self._calendar = calendar

    async def run_next(self) -> bool:
        parts = self._service.parts
        return await do_next(parts.store, parts.clock, parts.code_version, self._do)

    async def _do(self, item: Backtest, tell: Tell) -> Result:
        return await self.trial(item.setup, item.id, tell)

    async def trial(self, setup: Setup, source_id: UUID, tell: Tell) -> Result:
        """One test that counts as an attempt, whether it ends well or not."""
        trials = self._service.parts.trials
        trial_id = await trials.begin(setup, source_id)
        try:
            result = await self.test(setup, tell)
        except AppError as error:
            await trials.end(trial_id, None, error.message)
            raise
        await trials.end(trial_id, result, "")
        return result

    async def test(self, setup: Setup, tell: Tell, *, take: Take | None = None) -> Result:
        """One test, now.

        Only the final test has a `take`. It takes the place of the guard, and is called when all prices are
        there and before the first of them is used.
        """
        ready = await self._service.ready(setup, guarded=take is None)
        needed = await self._maker.bars_needed(ready)
        found = await self._library.load(ready, setup.start, setup.end, needed)
        job = make_job(setup, ready, found.items, found.past, self._calendar, found.notes)
        if take is not None:
            await take()
        if setup.kind is Kind.FAST:
            return await quick_look(job, self._maker)
        return await Simulation(job, self._maker).run(tell)
