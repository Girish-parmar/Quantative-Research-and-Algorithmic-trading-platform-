"""Builds tables of features from stored data, and checks them for leaks."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from itertools import pairwise
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Bar, Timeframe, TradingCalendar
from quantdesk.core.ids import new_id
from quantdesk.features.errors import FeatureError
from quantdesk.features.leakage import find_leaks, too_good
from quantdesk.features.models import FeatureKind, FeatureRequest, FeatureSet, FeatureSpec, FeatureTable, Leak
from quantdesk.features.ports import EventHistory, LevelVersions
from quantdesk.features.repository import FeatureSetRepository
from quantdesk.history.models import Adjustment
from quantdesk.history.ports import HistoryReader
from quantdesk.indicators.models import Array, Bars
from quantdesk.indicators.ports import IndicatorReader
from quantdesk.market_events.models import EventKind
from quantdesk.volatility.historical import yang_zhang

_NEW_YORK = ZoneInfo("America/New_York")
_OLDEST_LEVEL = 1
_LONGEST_CLOSED = timedelta(days=10)


@dataclass(frozen=True, slots=True)
class _Data:
    request: FeatureRequest
    bars: tuple[Bar, ...]
    parts: list[Bars]
    """The bars, cut at each split, because prices on both sides cannot be compared."""
    data_hash: str
    version: UUID

    @property
    def known_at(self) -> list[datetime]:
        return [bar.available_at for bar in self.bars]

    def each_part(self, function: Callable[[Bars], Array]) -> Array:
        return np.concatenate([function(part) for part in self.parts])


class FeatureService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        calendar: TradingCalendar,
        history: HistoryReader,
        indicators: IndicatorReader,
        levels: LevelVersions,
        events: EventHistory,
    ) -> None:
        self._database = database
        self._clock = clock
        self._calendar = calendar
        self._history = history
        self._indicators = indicators
        self._levels = levels
        self._events = events

    # ---- tables ----

    async def build(self, request: FeatureRequest, *, as_of: datetime) -> FeatureTable:
        data = await self._load(request, as_of)
        return await self._table(data, as_of)

    async def check(self, request: FeatureRequest, *, as_of: datetime) -> list[Leak]:
        """Look for features that use the future. An empty list is no proof, but a good sign."""
        data = await self._load(request, as_of)
        full = await self._table(data, as_of)
        pinned = replace(request, version=data.version)

        async def build(moment: datetime) -> FeatureTable:
            return await self.build(pinned, as_of=moment)

        leaks = await find_leaks(build, full)
        named = {leak.feature for leak in leaks}
        close = np.concatenate([part.close for part in data.parts])
        return leaks + [leak for leak in too_good(full, close) if leak.feature not in named]

    async def _load(self, request: FeatureRequest, as_of: datetime) -> _Data:
        if as_of > self._clock.now():
            raise FeatureError("The future is not known yet.")
        series = request.series
        daily_only = any(spec.kind is FeatureKind.HISTORICAL_VOLATILITY for spec in request.specs)
        if daily_only and series.timeframe is not Timeframe.D1:
            raise FeatureError("Historical volatility needs daily bars.")
        found = await self._history.bars(series, request.start, as_of, as_of=as_of, version=request.version)
        bars = found.bars
        cuts = [0, len(bars)]
        if series.adjustment is Adjustment.RAW:
            events = await self._events.between(
                series.instrument_id, bars[0].start, bars[-1].end, as_of=as_of
            )
            splits = [event.starts_at for event in events if event.kind is EventKind.SPLIT]
            cuts += [sum(bar.start < moment for bar in bars) for moment in splits]
        edges = sorted(set(cuts))
        parts = [Bars.of(bars[first:last]) for first, last in pairwise(edges)]
        return _Data(request, bars, parts, found.data_hash, found.version)

    async def _table(self, data: _Data, as_of: datetime) -> FeatureTable:
        columns = [_later(await self._column(spec, data, as_of), spec.lag) for spec in data.request.specs]
        return FeatureTable(
            data.request.series.instrument_id,
            as_of,
            tuple(data.known_at),
            tuple(spec.name for spec in data.request.specs),
            np.stack(columns, axis=1),
            data.data_hash,
            data.version,
        )

    async def _column(self, spec: FeatureSpec, data: _Data, as_of: datetime) -> Array:
        if spec.kind is FeatureKind.INDICATOR:
            return await self._indicator(spec, data)
        if spec.kind is FeatureKind.RETURN:
            return data.each_part(lambda bars: _returns(bars.close, spec.bars))
        if spec.kind is FeatureKind.HISTORICAL_VOLATILITY:
            if spec.bars < 2:
                raise FeatureError(f"{spec.name}: volatility needs at least 2 bars.")
            return data.each_part(lambda bars: yang_zhang(bars, spec.bars))
        if spec.kind is FeatureKind.IMPLIED_VOLATILITY:
            return await self._implied(data, as_of)
        moments = data.known_at
        found = await self._events.earnings_over_time(data.request.series.instrument_id, moments)
        days = [
            (e.at - m) / timedelta(days=1) if e.at else np.nan for e, m in zip(found, moments, strict=True)
        ]
        return np.array(days, dtype=np.float64)

    async def _indicator(self, spec: FeatureSpec, data: _Data) -> Array:
        found = await self._indicators.compute_many(
            spec.indicator, spec.parameters, data.parts, version=spec.version
        )
        if spec.output not in found[0]:
            raise FeatureError(f"{spec.name}: {spec.indicator} has no output called {spec.output}.")
        return np.concatenate([values[spec.output] for values in found])

    async def _implied(self, data: _Data, as_of: datetime) -> Array:
        """For each bar, the newest level that was known then. At most one trading day old."""
        moments = data.known_at
        first, last = moments[0] - _LONGEST_CLOSED, moments[-1]
        days = [s.opens.astimezone(_NEW_YORK).date() for s in self._calendar.sessions(first, last)]
        number = {day: index for index, day in enumerate(days)}
        versions = await self._levels.versions(
            data.request.series.instrument_id, days[0], days[-1], as_of=as_of
        )
        by_time = sorted((level.available_at, day, level.value) for day, level in versions)
        result, known, place = np.full(len(moments), np.nan), dict[date, float | None](), 0
        for index, moment in enumerate(moments):
            while place < len(by_time) and by_time[place][0] <= moment:
                known[by_time[place][1]] = by_time[place][2]
                place += 1
            today = number.get(moment.astimezone(_NEW_YORK).date())
            newest = max(known, default=None)
            if today is None or newest is None or today - number.get(newest, -99) > _OLDEST_LEVEL:
                continue
            value = known[newest]
            result[index] = np.nan if value is None else value
        return result

    # ---- saved lists ----

    async def save(self, name: str, specs: tuple[FeatureSpec, ...], *, by: UUID) -> FeatureSet:
        """Add the next version, or return the newest one if nothing changed."""
        if not name.strip() or not specs:
            raise FeatureError("Give a name and at least one feature.")
        async with self._database.transaction() as session:
            repository = FeatureSetRepository(session)
            await repository.lock(name)
            newest = await repository.newest(name)
            if newest is not None and newest.specs == specs:
                return newest
            version = newest.version + 1 if newest else 1
            item = FeatureSet(new_id(), name, version, specs, by, self._clock.now())
            await repository.add(item)
        return item

    async def get(self, set_id: UUID) -> FeatureSet:
        async with self._database.transaction() as session:
            found = await FeatureSetRepository(session).get(set_id)
        if found is None:
            raise FeatureError("This list of features does not exist.")
        return found


def _returns(close: Array, bars: int) -> Array:
    result = np.full(len(close), np.nan)
    positive = np.log(np.where(close > 0, close, np.nan))
    result[bars:] = positive[bars:] - positive[:-bars]
    return result


def _later(values: Array, lag: int) -> Array:
    if lag == 0:
        return values
    return np.concatenate([np.full(min(lag, len(values)), np.nan), values[:-lag]])
