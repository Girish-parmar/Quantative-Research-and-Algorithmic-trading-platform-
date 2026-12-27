"""Teaches models and compares them on later days. The dummy is always one of them.

A model never sees the prices of the last year. They belong to the final test of the strategy that uses it.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from statistics import NormalDist
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
from sklearn.metrics import roc_auc_score

from quantdesk.core.clock import Clock
from quantdesk.core.config import ValidationMarks
from quantdesk.core.domain import Timeframe
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.features.models import FeatureRequest
from quantdesk.history.models import Adjustment, Series
from quantdesk.history.ports import HistoryReader
from quantdesk.ml.classic import chances, learn
from quantdesk.ml.errors import LeakError, ModelInputError
from quantdesk.ml.labels import answers
from quantdesk.ml.models import (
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
    Wish,
)
from quantdesk.ml.ports import FeatureTables, RunStore
from quantdesk.validation.holdout import KEPT
from quantdesk.validation.splits import walk_forward

FEWEST_ROWS = 200
MOST_ROWS = 100_000
MOST_ITEMS = 50
MOST_FEATURES = 50
MOST_PARTS = 10
"""All five are my choices."""
_LOGGER = logging.getLogger(__name__)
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
    return mean, mean / np.sqrt(spread / count) if spread > 0 else 0.0


def losses(chance: Array, y: Array) -> Array:
    safe = np.clip(chance, 1e-6, 1 - 1e-6)
    found: Array = -(y * np.log(safe) + (1 - y) * np.log(1 - safe))
    return found


def score(chance: Array, y: Array) -> Score:
    auc = float(roc_auc_score(y, chance)) if len(np.unique(y)) == 2 else None
    right = float(((chance > 0.5) == (y == 1)).mean())
    return Score(float(losses(chance, y).mean()), float(((chance - y) ** 2).mean()), auc, right)


def by_day(begins: Array, values: Array) -> Array:
    """The average of each day, because rows of one day are not independent."""
    _, places = np.unique(begins, return_inverse=True)
    found: Array = np.bincount(places, values) / np.bincount(places)
    return found


@dataclass(frozen=True, slots=True, eq=False)
class Tested:
    """What one method said about all test rows, part after part."""

    method: Method
    parts: list[Array]


def judge(
    samples: Samples, tests: Sequence[Places], said: Sequence[Tested], shared: int, needed: float
) -> tuple[MethodLine, ...]:
    """`said` begins with the dummy."""
    rows = np.concatenate(tests)
    y, begins = samples.y[rows], samples.begins[rows]
    lines = []
    for one in said:
        chance = np.concatenate(one.parts)
        better = sure = None
        if one.method is not Method.DUMMY:
            gains = losses(np.concatenate(said[0].parts), y) - losses(chance, y)
            better, sure = advantage(by_day(begins, gains), shared)
        parts = tuple(score(part, samples.y[test]) for part, test in zip(one.parts, tests, strict=True))
        passed = sure is not None and sure >= needed
        # The dummy says another number in each part, so the parts cannot be put in one order.
        known = [part.auc for part in parts if part.auc is not None]
        whole = replace(score(chance, y), auc=sum(known) / len(known) if known else None)
        lines.append(MethodLine(one.method, whole, parts, better, sure, passed))
    return tuple(lines)


def _moment(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _period(samples: Samples, train: Places, test: Places) -> Period:
    return Period(
        _moment(samples.ends[train].max()), _moment(samples.begins[test].min()),
        _moment(samples.begins[test].max()), len(train), len(test),
    )  # fmt: skip


# ---- the queue ----


@dataclass(frozen=True, slots=True)
class ModelParts:
    store: RunStore
    features: FeatureTables
    history: HistoryReader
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
            report = await self._do(item, tell)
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
        methods = [Method.DUMMY, *(method for method in wish.methods if method is not Method.DUMMY)]
        splits = list(folds(samples.begins, samples.ends, wish.parts))
        said = [Tested(method, []) for method in methods]
        for number, (train, test) in enumerate(splits):
            for place, one in enumerate(said):
                await tell((number + place / len(said)) / len(splits))
                one.parts.append(
                    await asyncio.to_thread(_learn_and_say, one.method, samples, train, test, wish.seed)
                )
        tried = attempts(await self._parts.store.wishes(), wish)
        needed = needed_sureness(tried, float(self._parts.marks.min_t_statistic), self._parts.false_passes)
        lines = judge(samples, [test for _, test in splits], said, wish.label.bars, needed)
        passed = [line for line in lines if line.passed]
        best = min(passed, key=lambda line: line.score.log_loss).method if passed else None
        notes = [
            f"{tried} attempts were made on these instruments and days. Each one makes luck more likely."
        ]
        if best is None:
            notes.insert(0, "No model was better than the dummy. There is no edge here.")
        return Report(
            lines=lines, periods=tuple(_period(samples, *split) for split in splits), best=best,
            needed=needed, attempts=tried, rows=len(samples.y), up_share=float(samples.y.mean()),
            names=tuple(spec.name for spec in wish.features), data=data, notes=tuple(notes),
        )  # fmt: skip

    async def _samples(self, wish: Wish) -> tuple[Samples, dict[str, str]]:
        first = datetime.combine(wish.start, time(), _NEW_YORK)
        last = datetime.combine(wish.end + timedelta(days=1), time(), _NEW_YORK)
        found, data = [], {}
        for number, key in enumerate(wish.instrument_ids):
            series = Series(key, Timeframe.D1, wish.source, Adjustment(wish.prices))
            request = FeatureRequest(series, first, wish.features)
            leaks = await self._parts.features.check(request, as_of=last)
            if leaks:
                raise LeakError(f"The feature {leaks[0].feature} uses the future: {leaks[0].reason}.")
            table = await self._parts.features.build(request, as_of=last)
            bars = await self._parts.history.bars(series, first, last, as_of=last, version=table.version)
            told = answers(bars.bars, wish.label)
            begins = np.array([moment.timestamp() for moment in table.known_at])
            items = np.full(len(begins), number, dtype=np.intp)
            found.append(Samples(table.values, told.value, begins, told.known_at, items))
            data[str(key)] = table.data_hash
        return _joined(found), data


def _learn_and_say(method: Method, samples: Samples, train: Places, test: Places, seed: int) -> Array:
    numbers = learn(method, samples.x[train], samples.y[train], seed=seed)
    return chances(method, numbers, samples.x[test])


def _joined(found: Sequence[Samples]) -> Samples:
    """All instruments together in time order. A row without a feature or an answer is left out."""
    x = np.concatenate([one.x for one in found])
    y, begins, ends = (
        np.concatenate([getattr(one, name) for one in found]) for name in ("y", "begins", "ends")
    )
    items = np.concatenate([one.items for one in found])
    order = np.lexsort((items, begins))
    order = order[np.isfinite(x).all(axis=1)[order] & np.isfinite(y)[order]]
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
        for method in other.methods
        if set(other.instrument_ids) & set(wish.instrument_ids)
        and other.start <= wish.end
        and wish.start <= other.end
    }
    return len({one for one in tried if one[1] is not Method.DUMMY})
