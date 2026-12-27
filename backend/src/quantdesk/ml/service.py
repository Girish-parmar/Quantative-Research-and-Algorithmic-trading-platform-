"""Teaches models and compares them on later days. The dummy is always one of them.

A model never sees the prices of the last year. They belong to the final test of the strategy that uses it.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from itertools import pairwise
from math import sqrt
from statistics import NormalDist
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.core.clock import Clock
from quantdesk.core.config import ValidationMarks
from quantdesk.core.domain import Bar, Timeframe
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.features.models import FeatureRequest, FeatureTable
from quantdesk.history.models import Adjustment, Series
from quantdesk.history.ports import HistoryReader
from quantdesk.ml.classic import chances, learn
from quantdesk.ml.errors import LeakError, ModelInputError
from quantdesk.ml.labels import answers
from quantdesk.ml.models import (
    AGENTS,
    CLASSIC,
    NETWORKS,
    SEEDS,
    WINDOW,
    Array,
    Method,
    MethodLine,
    ModelRun,
    Period,
    Places,
    Report,
    RunState,
    Samples,
    Score,
    TradingLine,
    Wish,
)
from quantdesk.ml.ports import FeatureTables, Fees, RunStore
from quantdesk.ml.rl_env import CASH, Fee, Track, TradingEnv, play, random_actions, trading_folds
from quantdesk.validation.holdout import KEPT
from quantdesk.validation.splits import walk_forward

FEWEST_ROWS = 200
MOST_ROWS = 100_000
MOST_ITEMS = 50
MOST_FEATURES = 50
MOST_PARTS = 10
"""All five are my choices."""
MOST_TRADED = 10
"""An agent learns by trading day after day, which is slow (my choice)."""
MOST_SPREAD = 0.1
RANDOM_RUNS = 200
_SHARED = 5
"""Returns of so many neighbouring days may be alike (my choice)."""
_LOGGER = logging.getLogger(__name__)
_TINY = 1e-12
_NEW_YORK = ZoneInfo("America/New_York")

type Tell = Callable[[float], Awaitable[None]]


class _StoppedError(Exception):
    pass


# ---- the comparison ----


def folds(begins: Array, ends: Array, parts: int) -> Iterator[tuple[Places, Places]]:
    """Each test is on later days than everything before it. Rows of one day are never divided.

    A row is learned from only if its answer was known before the test begins.
    """
    days = np.unique(begins)
    for split in walk_forward(len(days), parts, first=len(days) // 2):
        first, last = days[split.test[0]], days[split.test[-1]]
        yield np.flatnonzero(ends < first), np.flatnonzero((begins >= first) & (begins <= last))


def needed_sureness(attempts: int, least: float, false_passes: float) -> float:
    """With many attempts one of them looks good by luck, so each has to be surer."""
    return max(least, NormalDist().inv_cdf(1 - false_passes / attempts))


def advantage(gains: Array, shared: int) -> tuple[float, float]:
    """The average gain of a day, and the same in standard errors.

    Answers of neighbouring days overlap for `shared` days, so those days say partly the same. Source: Newey
    and West, "A Simple, Positive Semi-Definite, Heteroskedasticity and Autocorrelation Consistent Covariance
    Matrix" (1987).
    """
    count, mean = len(gains), float(gains.mean())
    line = gains - mean
    spread = float(line @ line) / count
    for lag in range(1, min(shared, count - 1) + 1):
        spread += 2 * (1 - lag / (shared + 1)) * float(line[lag:] @ line[:-lag]) / count
    if abs(mean) < _TINY or spread <= 0:
        return mean, 0.0  # a rounding error is no gain, however regular it is
    return mean, mean / sqrt(spread / count)


def losses(chance: Array, y: Array) -> Array:
    safe = np.clip(chance, 1e-6, 1 - 1e-6)
    found: Array = -(y * np.log(safe) + (1 - y) * np.log(1 - safe))
    return found


def order(chance: Array, y: Array) -> float | None:
    """How often a row that went up got a higher chance than one that did not (AUC). Equal ones count half."""
    up, down = np.sort(chance[y == 1]), chance[y == 0]
    if not len(up) or not len(down):
        return None
    above = len(up) - np.searchsorted(up, down, "right")
    same = np.searchsorted(up, down, "right") - np.searchsorted(up, down, "left")
    return float((above + same / 2).sum() / (len(up) * len(down)))


def score(chance: Array, y: Array) -> Score:
    auc = order(chance, y)
    right = float(((chance > 0.5) == (y == 1)).mean())
    return Score(float(losses(chance, y).mean()), float(((chance - y) ** 2).mean()), auc, right)


def by_day(begins: Array, values: Array) -> Array:
    """The average of each day, because rows of one day are not independent."""
    _, places = np.unique(begins, return_inverse=True)
    found: Array = np.bincount(places, values) / np.bincount(places)
    return found


@dataclass(frozen=True, slots=True, eq=False)
class Said:
    """What one method said about all test rows, part after part. One line for each seed."""

    method: Method
    parts: list[Array]


def judge(
    samples: Samples, tests: Sequence[Places], said: Sequence[Said], shared: int, needed: float
) -> tuple[MethodLine, ...]:
    """`said` begins with the dummy."""
    rows = np.concatenate(tests)
    y, begins = samples.y[rows], samples.begins[rows]
    lines: list[MethodLine] = []
    lost = {one.method: _lost(one, y) for one in said}
    for one in said:
        chance = np.concatenate([part.mean(axis=0) for part in one.parts])
        parts = tuple(
            score(part.mean(axis=0), samples.y[test]) for part, test in zip(one.parts, tests, strict=True)
        )
        # The dummy says another number in each part, so the parts cannot be put in one order.
        known = [part.auc for part in parts if part.auc is not None]
        whole = replace(score(chance, y), auc=sum(known) / len(known) if known else None)
        if one.method is Method.DUMMY:
            lines.append(MethodLine(one.method, whole, parts, None, None, passed=False))
            continue
        better, sure = advantage(by_day(begins, lost[Method.DUMMY] - lost[one.method]), shared)
        line = MethodLine(one.method, whole, parts, better, sure, sure >= needed)
        if one.method in NETWORKS:
            line = _against_classic(line, one, y, begins, lost, lines, shared, needed)
        lines.append(line)
    return tuple(lines)


def _lost(one: Said, y: Array) -> Array:
    """For each row. For several seeds it is their average mistake, so a lucky one cannot hide the others."""
    found: Array = np.concatenate([losses(part, y_part) for part, y_part in _with_answers(one, y)], axis=1)
    return found.mean(axis=0)


def _with_answers(one: Said, y: Array) -> Iterator[tuple[Array, Array]]:
    edges = np.cumsum([0, *(part.shape[1] for part in one.parts)])
    for part, (first, last) in zip(one.parts, pairwise(edges), strict=True):
        yield part, y[first:last]


def _against_classic(
    line: MethodLine, one: Said, y: Array, begins: Array, lost: Mapping[Method, Array],
    before: Sequence[MethodLine], shared: int, needed: float,
) -> MethodLine:  # fmt: skip
    """The classic model that was the best on the same days is the rival."""
    rival = min((x for x in before if x.method in CLASSIC), key=lambda x: x.score.log_loss).method
    _, sure = advantage(by_day(begins, lost[rival] - lost[one.method]), shared)
    seeds = tuple(score(np.concatenate(each), y) for each in zip(*one.parts, strict=True))
    return replace(line, seeds=seeds, rival=rival, rival_sureness=sure, passed=line.passed and sure >= needed)


def _moment(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _period(samples: Samples, train: Places, test: Places) -> Period:
    return Period(
        _moment(samples.ends[train].max()), _moment(samples.begins[test].min()),
        _moment(samples.begins[test].max()), len(train), len(test),
    )  # fmt: skip


# ---- agents ----


@dataclass(frozen=True, slots=True, eq=False)
class Traded:
    """One test of one way to trade. Every instrument has an account of its own."""

    days: Array
    """The average return of the accounts on each day."""
    trades: int
    costs: float
    held: float


def trade(
    tracks: Sequence[Track], fees: Sequence[Fee], spread: float, actions: Sequence[Sequence[int]]
) -> Traded:
    returns, trades, costs = [], 0, 0.0
    for track, fee, said in zip(tracks, fees, actions, strict=True):
        world = TradingEnv(track, fee, spread=spread)
        returns.append(play(world, said))
        trades += len(world.deals)
        costs += world.costs
    begins = np.concatenate([track.begins[1:] for track in tracks])
    held = float(np.concatenate([np.array(said) for said in actions]).mean())
    return Traded(by_day(begins, np.concatenate(returns)), trades, costs / (CASH * len(tracks)), held)


def growth(days: Array) -> float:
    return float(np.prod(1 + days) - 1)


def _line(name: str, runs: Sequence[Sequence[Traded]], **more: Any) -> TradingLine:
    """`runs` are the starts or the random runs, each with all its tests."""
    count = len(runs)
    parts = [np.mean([run[part].days for run in runs], axis=0) for part in range(len(runs[0]))]
    return TradingLine(
        name, growth(np.concatenate(parts)), tuple(growth(part) for part in parts),
        sum(part.trades for run in runs for part in run) / count,
        sum(part.costs for run in runs for part in run) / count,
        float(np.mean([part.held for run in runs for part in run])), **more,
    )  # fmt: skip


def _days(run: Sequence[Traded]) -> Array:
    return np.concatenate([part.days for part in run])


def judge_agent(
    method: Method, starts: Sequence[Sequence[Traded]], holding: Sequence[Traded],
    by_luck: Sequence[Sequence[Traded]], needed: float, false_passes: float,
) -> TradingLine:  # fmt: skip
    """It must be surely better than nothing and than holding, and better than nearly all luck."""
    days = np.mean([_days(run) for run in starts], axis=0)
    nothing = advantage(days, _SHARED)[1]
    held = advantage(days - _days(holding), _SHARED)[1]
    luck = float(np.mean([growth(_days(run)) < growth(days) for run in by_luck]))
    return _line(
        method, starts, seeds=tuple(growth(_days(run)) for run in starts), against_nothing=nothing,
        against_holding=held, better_than_random=luck,
        passed=nothing >= needed and held >= needed and luck >= 1 - false_passes,
    )  # fmt: skip


# ---- the queue ----


@dataclass(frozen=True, slots=True)
class ModelParts:
    store: RunStore
    features: FeatureTables
    history: HistoryReader
    fees: Fees
    clock: Clock
    marks: ValidationMarks
    false_passes: float
    """How often luck may pass, from the owner's file."""
    code_version: str


class ModelService:
    def __init__(self, parts: ModelParts) -> None:
        self._parts = parts

    async def ask(self, wish: Wish, *, by: UUID, key: str) -> ModelRun:
        _check(wish)
        now = self._parts.clock.now()
        first_kept = now.astimezone(_NEW_YORK).date() - KEPT
        if wish.end >= first_kept:
            raise LeakError(
                f"The prices from {first_kept} on are kept for the final test of the strategy that uses it.",
                code=ErrorCode.HOLDOUT_USED,
                action=f"End the learning on {first_kept - timedelta(days=1)} or before.",
            )
        item = ModelRun(
            new_id(), wish, RunState.WAITING, 0.0, "", self._parts.code_version, by, now, None, None
        )
        saved = await self._parts.store.add(item, key)
        if saved.wish != wish:
            raise ModelInputError("This key was already used for something else.")
        return saved

    async def get(self, run_id: UUID) -> ModelRun:
        found = await self._parts.store.get(run_id)
        if found is None:
            raise ModelInputError("This model does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, limit: int = 50) -> list[ModelRun]:
        return await self._parts.store.newest(limit)

    async def stop(self, run_id: UUID) -> ModelRun:
        await self.get(run_id)
        if not await self._parts.store.stop(run_id, self._parts.clock.now()):
            raise ModelInputError("This run has already ended.", code=ErrorCode.INPUT_WRONG_STATE)
        return await self.get(run_id)


def _check(wish: Wish) -> None:
    if not 1 <= len(wish.instrument_ids) <= MOST_ITEMS:
        raise ModelInputError(f"Choose between 1 and {MOST_ITEMS} instruments.")
    if not 1 <= len(wish.features) <= MOST_FEATURES:
        raise ModelInputError(f"Choose between 1 and {MOST_FEATURES} features.")
    if not set(wish.methods) - {Method.DUMMY}:
        raise ModelInputError("Choose at least one method beside the dummy.")
    for what in (wish.instrument_ids, wish.methods, [spec.name for spec in wish.features]):
        if len(set(what)) != len(what):
            raise ModelInputError("Something is there twice.")
    if wish.prices not in {Adjustment.SPLIT, Adjustment.ALL}:
        raise ModelInputError("Use prices that are adjusted for splits. Raw prices jump at a split.")
    if set(wish.methods) & AGENTS:
        if set(wish.methods) - AGENTS - {Method.DUMMY}:
            raise ModelInputError(
                "Agents are compared by their returns, so each kind needs a run of its own."
            )
        if len(wish.instrument_ids) > MOST_TRADED:
            raise ModelInputError(f"Agents can trade at most {MOST_TRADED} instruments.")
    if not 0 <= wish.spread <= MOST_SPREAD:
        raise ModelInputError(f"The spread must be between 0 and {MOST_SPREAD}.")
    if wish.end <= wish.start:
        raise ModelInputError("The time ends before it starts.")
    if not 2 <= wish.parts <= MOST_PARTS or not 0 <= wish.seed < 2**31:
        raise ModelInputError(f"Use 2 to {MOST_PARTS} parts, and a seed that is zero or more.")


class ModelWorker:
    def __init__(self, parts: ModelParts) -> None:
        self._parts = parts

    async def run_next(self) -> bool:
        """Do the oldest run that waits. False if there is none."""
        store, clock = self._parts.store, self._parts.clock
        item = await store.claim(clock.now(), self._parts.code_version)
        if item is None:
            return False

        async def tell(progress: float) -> None:
            if not await store.tell(item.id, progress, clock.now()):
                raise _StoppedError

        report, problem = None, ""
        try:
            do = self._do_agents if set(item.wish.methods) & AGENTS else self._do
            report = await do(item, tell)
        except _StoppedError:
            return True
        except AppError as error:
            problem = error.message
        except Exception:
            _LOGGER.exception("models.failed", extra={"fields": {"run": str(item.id)}})
            problem = "Something unexpected happened. The details are in the log."
        await store.finish(item.id, clock.now(), report, problem)
        return True

    async def _do(self, item: ModelRun, tell: Tell) -> Report:
        wish = item.wish
        await tell(0.0)
        samples, data = await self._samples(wish)
        methods = compared(wish.methods)
        splits = list(folds(samples.begins, samples.ends, wish.parts))
        said = [Said(method, []) for method in methods]
        for number, (train, test) in enumerate(splits):
            for place, one in enumerate(said):
                found = []
                for seed in range(SEEDS if one.method in NETWORKS else 1):
                    await tell((number + place / len(said)) / len(splits))
                    found.append(
                        await asyncio.to_thread(
                            _learn_and_say, one.method, samples, train, test, wish.seed + seed
                        )
                    )
                one.parts.append(np.stack(found))
        tried, needed = await self._needed(wish)
        lines = judge(samples, [test for _, test in splits], said, wish.label.bars, needed)
        passed = [line for line in lines if line.passed]
        best = min(passed, key=lambda line: line.score.log_loss).method if passed else None
        notes = [_tried(tried)]
        if best is None:
            notes.insert(0, "No model was better than the dummy. There is no edge here.")
        notes += [
            f"The network {line.method} was not better than {line.rival}, a classic model, so it is not used."
            for line in lines
            if line.rival is not None and not line.passed
        ]
        return Report(
            lines=lines, periods=tuple(_period(samples, *split) for split in splits), best=best,
            needed=needed, attempts=tried, rows=len(samples.y), up_share=float(samples.y.mean()),
            names=tuple(spec.name for spec in wish.features), data=data, notes=tuple(notes),
        )  # fmt: skip

    async def _needed(self, wish: Wish) -> tuple[int, float]:
        tried = attempts(await self._parts.store.wishes(), wish)
        return tried, needed_sureness(
            tried, float(self._parts.marks.min_t_statistic), self._parts.false_passes
        )

    async def _do_agents(self, item: ModelRun, tell: Tell) -> Report:
        wish = item.wish
        await tell(0.0)
        tracks, data = await self._tracks(wish)
        fees = [await self._parts.fees.of(key) for key in wish.instrument_ids]
        methods = [method for method in wish.methods if method in AGENTS]
        runs: dict[Method, list[list[Traded]]] = {method: [[] for _ in range(SEEDS)] for method in methods}
        luck: dict[Method, list[list[Traded]]] = {
            method: [[] for _ in range(RANDOM_RUNS)] for method in methods
        }
        nothing: list[Traded] = []
        holding: list[Traded] = []
        periods = []
        splits = list(trading_folds([track.begins for track in tracks], wish.parts))
        random = np.random.default_rng(wish.seed)
        for number, (last, first, end) in enumerate(splits):
            old = _part(tracks, fees, -np.inf, last)
            new = _part(tracks, fees, last, end)
            periods.append(
                Period(
                    _moment(last), _moment(first), _moment(end), sum(len(track.days) for track in old[0]),
                    sum(len(track.days) - 1 for track in new[0]),
                )
            )  # fmt: skip
            for line, action in ((nothing, 0), (holding, 1)):
                same = [[action] * (len(track.days) - 1) for track in new[0]]
                line.append(trade(*new, wish.spread, same))
            for place, method in enumerate(methods):
                said = []
                for seed in range(SEEDS):
                    await tell((number + (place + seed / SEEDS) / len(methods)) / len(splits))
                    said.append(
                        await asyncio.to_thread(_learn_to_trade, method, old, new, wish, wish.seed + seed)
                    )
                    runs[method][seed].append(trade(*new, wish.spread, said[seed]))
                found = await asyncio.to_thread(_by_luck, new, wish.spread, said, random)
                for line, one in zip(luck[method], found, strict=True):
                    line.append(one)
        tried, needed = await self._needed(wish)
        lines = [
            _line("nothing", [nothing]),
            _line("holding", [holding]),
            _line("random", [run for method in methods for run in luck[method]]),
        ]
        lines += [
            judge_agent(method, runs[method], holding, luck[method], needed, self._parts.false_passes)
            for method in methods
        ]
        passed = [line for line in lines if line.passed]
        best = Method(max(passed, key=lambda line: line.total_return).name) if passed else None
        notes = [_tried(tried)]
        if best is None:
            notes.insert(
                0, "No agent was better than nothing, holding and random trading. There is no edge here."
            )
        notes.append("A share that is still held at the end of a test counts with its last price.")
        moves = np.concatenate([np.diff(track.close) > 0 for track in tracks])
        return Report(
            lines=(), periods=tuple(periods), best=best, needed=needed, attempts=tried,
            rows=sum(len(track.days) for track in tracks), up_share=float(moves.mean()),
            names=tuple(spec.name for spec in wish.features), data=data, notes=tuple(notes),
            trading=tuple(lines),
        )  # fmt: skip

    async def _tracks(self, wish: Wish) -> tuple[list[Track], dict[str, str]]:
        found, data = [], {}
        for key in wish.instrument_ids:
            table, bars = await self._read(key, wish)
            data[str(key)] = table.data_hash
            good = np.flatnonzero(np.isfinite(table.values).all(axis=1))
            if len(good) < FEWEST_ROWS:
                raise ModelInputError(
                    f"An instrument has {len(good)} complete days. An agent needs {FEWEST_ROWS} of each."
                )
            known = np.array([moment.timestamp() for moment in table.known_at])
            opens, closes = (
                np.array([float(getattr(bar, name)) for bar in bars]) for name in ("open", "close")
            )
            days = tuple(bars[place].start.astimezone(_NEW_YORK).date() for place in good)
            found.append(Track(table.values[good], opens[good], closes[good], known[good], days))
        return found, data

    async def _read(self, key: UUID, wish: Wish) -> tuple[FeatureTable, tuple[Bar, ...]]:
        """The features and the bars of one instrument, day by day the same."""
        first = datetime.combine(wish.start, time(), _NEW_YORK)
        last = datetime.combine(wish.end + timedelta(days=1), time(), _NEW_YORK)
        series = Series(key, Timeframe.D1, wish.source, Adjustment(wish.prices))
        request = FeatureRequest(series, first, wish.features)
        leaks = await self._parts.features.check(request, as_of=last)
        if leaks:
            raise LeakError(f"The feature {leaks[0].feature} uses the future: {leaks[0].reason}.")
        table = await self._parts.features.build(request, as_of=last)
        bars = await self._parts.history.bars(series, first, last, as_of=last, version=table.version)
        return table, tuple(bars.bars)

    async def _samples(self, wish: Wish) -> tuple[Samples, dict[str, str]]:
        found, data = [], {}
        window = WINDOW if set(wish.methods) & NETWORKS else 1
        for number, key in enumerate(wish.instrument_ids):
            table, bars = await self._read(key, wish)
            told = answers(bars, wish.label)
            begins = np.array([moment.timestamp() for moment in table.known_at])
            items = np.full(len(begins), number, dtype=np.intp)
            found.append(Samples(days_before(table.values, window), told.value, begins, told.known_at, items))
            data[str(key)] = table.data_hash
        return _joined(found), data


def _tried(count: int) -> str:
    return f"{count} attempts were made on these instruments and days. Each one makes luck more likely."


type _Some = tuple[list[Track], list[Fee]]


def _part(tracks: Sequence[Track], fees: Sequence[Fee], first: float, last: float) -> _Some:
    """These days of each instrument that has enough of them."""
    found: _Some = ([], [])
    for track, fee in zip(tracks, fees, strict=True):
        one = track.between(
            int(np.searchsorted(track.begins, first)), int(np.searchsorted(track.begins, last, "right"))
        )
        if len(one.days) >= 2:
            found[0].append(one)
            found[1].append(fee)
    return found


def _learn_to_trade(method: Method, old: _Some, new: _Some, wish: Wish, seed: int) -> list[list[int]]:
    from quantdesk.ml import rl_agents  # it loads PyTorch, which no other process needs

    numbers = rl_agents.learn(method, *old, spread=wish.spread, seed=seed)
    return [rl_agents.positions(numbers, track.x[:-1]) for track in new[0]]


def _by_luck(
    new: _Some, spread: float, said: Sequence[Sequence[Sequence[int]]], random: np.random.Generator
) -> list[Traded]:
    """Each run copies how often one of the starts traded, but not when."""
    return [
        trade(*new, spread, [random_actions(line, random) for line in said[number % len(said)]])
        for number in range(RANDOM_RUNS)
    ]


def _learn_and_say(method: Method, samples: Samples, train: Places, test: Places, seed: int) -> Array:
    if method in NETWORKS:
        from quantdesk.ml import neural  # it loads PyTorch, which no other process needs

        known = Samples(*(getattr(samples, name)[train] for name in ("x", "y", "begins", "ends", "items")))
        return neural.chances(method, neural.learn(method, known, seed=seed), samples.x[test])
    numbers = learn(method, samples.x[train, -1], samples.y[train], seed=seed)
    return chances(method, numbers, samples.x[test, -1])


def compared(methods: Sequence[Method]) -> list[Method]:
    """The dummy comes first. A network is always compared with the classic models too."""
    base = [Method.DUMMY, *(CLASSIC if set(methods) & NETWORKS else ())]
    networks = [method for method in methods if method in NETWORKS]
    return [*base, *(m for m in methods if m not in {*base, *networks}), *networks]


def days_before(values: Array, window: int) -> Array:
    """For each day the features of the last `window` days. They are not known on the first days."""
    whole = np.concatenate([np.full((window - 1, values.shape[1]), np.nan), values])
    found: Array = np.lib.stride_tricks.sliding_window_view(whole, window, axis=0).transpose(0, 2, 1)
    return found


def _joined(found: Sequence[Samples]) -> Samples:
    """All instruments together in time order. A row without a feature or an answer is left out."""
    x = np.concatenate([one.x for one in found])
    y, begins, ends = (
        np.concatenate([getattr(one, name) for one in found]) for name in ("y", "begins", "ends")
    )
    items = np.concatenate([one.items for one in found])
    order = np.lexsort((items, begins))
    order = order[np.isfinite(x).all(axis=(1, 2))[order] & np.isfinite(y)[order]]
    if not FEWEST_ROWS <= len(order) <= MOST_ROWS:
        raise ModelInputError(
            f"There are {len(order)} complete rows. A model needs at least {FEWEST_ROWS}, "
            f"and at most {MOST_ROWS:,} are possible."
        )
    return Samples(x[order], y[order], begins[order], ends[order], items[order])


def attempts(all_wishes: Sequence[Wish], wish: Wish) -> int:
    """Every different model that saw one of these instruments in these days. This one is among them."""
    tried = {
        (repr(replace(other, methods=())), method)
        for other in [*all_wishes, wish]
        for method in compared(other.methods)
        if set(other.instrument_ids) & set(wish.instrument_ids)
        and other.start <= wish.end
        and wish.start <= other.end
    }
    return len({one for one in tried if one[1] is not Method.DUMMY})
