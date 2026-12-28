"""The condition tree of scans and strategies, and the one engine that answers it for both.

An answer is true, false or unknown. Unknown never counts as true, so missing data starts nothing.
"""

import re
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from typing import Literal
from uuid import UUID

import numpy as np

from quantdesk.core.errors import AppError
from quantdesk.indicators.models import Bars, Values
from quantdesk.indicators.ports import IndicatorReader
from quantdesk.scanner.errors import ConditionError
from quantdesk.scanner.ports import MeasureReader

MAX_DEPTH = 5
MAX_COMPARISONS = 30
SETTLING_BARS = 400
"""Extra bars, so that smoothed values settle and a day of minutes is complete (my choice)."""
MAX_BEHIND = 1
"""How many finished bars may be missing at the end."""

type Scalar = int | Decimal | str | bool
type Line = np.ndarray[tuple[int], np.dtype[np.float64]]
"""One value for every bar."""

_NAME = re.compile(r"[a-z][a-z0-9_]{0,59}")
_PARAMETER = re.compile(r"\$[a-z][a-z0-9_]{0,39}")
_COLUMNS = ("open", "high", "low", "close", "volume")


# ---- the tree ----


@dataclass(frozen=True, slots=True)
class Number:
    value: Decimal | str
    """Text is the name of a parameter, such as "$limit"."""

    def __str__(self) -> str:
        return self.value if isinstance(self.value, str) else f"{self.value.normalize():f}"


@dataclass(frozen=True, slots=True)
class PriceValue:
    column: str

    def __str__(self) -> str:
        return self.column


@dataclass(frozen=True, slots=True)
class IndicatorValue:
    name: str
    parameters: tuple[tuple[str, Scalar], ...]
    output: str = "value"
    version: str | None = None

    def __str__(self) -> str:
        inside = ", ".join(f"{name}={value}" for name, value in self.parameters)
        return f"{self.name}({inside})" + ("" if self.output == "value" else f".{self.output}")


@dataclass(frozen=True, slots=True)
class MeasureValue:
    name: str
    field: str = "value"
    benchmark: UUID | None = None
    model: UUID | None = None

    def __str__(self) -> str:
        return self.name + ("" if self.field == "value" else f".{self.field}")


type Operand = Number | PriceValue | IndicatorValue | MeasureValue


class Op(StrEnum):
    ABOVE = ">"
    AT_LEAST = ">="
    BELOW = "<"
    AT_MOST = "<="
    CROSSES_ABOVE = "crosses_above"
    CROSSES_BELOW = "crosses_below"


_CROSSINGS = (Op.CROSSES_ABOVE, Op.CROSSES_BELOW)


@dataclass(frozen=True, slots=True)
class Comparison:
    left: Operand
    op: Op
    right: Operand

    def __str__(self) -> str:
        return f"{self.left} {self.op.replace('_', ' ')} {self.right}"


@dataclass(frozen=True, slots=True)
class Group:
    how: Literal["all", "any"]
    parts: tuple["Condition", ...]

    def __str__(self) -> str:
        if len(self.parts) == 1:
            return str(self.parts[0])
        return f" {'and' if self.how == 'all' else 'or'} ".join(f"({part})" for part in self.parts)


type Condition = Comparison | Group


# ---- reading and writing the format ----


def parse(data: object) -> Condition:
    condition = _condition(data, 0)
    if len(comparisons(condition)) > MAX_COMPARISONS:
        raise ConditionError(f"There are too many comparisons. Use at most {MAX_COMPARISONS}.")
    return condition


def _condition(data: object, depth: int) -> Condition:
    if depth > MAX_DEPTH:
        raise ConditionError("The conditions are nested too deep.")
    if not isinstance(data, Mapping):
        raise ConditionError("A condition needs 'all', 'any', or 'left', 'op' and 'right'.")
    if set(data) == {"left", "op", "right"}:
        return _comparison(data)
    for how in ("all", "any"):
        parts = data.get(how)
        if set(data) == {how} and isinstance(parts, list) and parts:
            return Group(how, tuple(_condition(part, depth + 1) for part in parts))
    raise ConditionError("A condition needs 'all' or 'any' with a list, or 'left', 'op' and 'right'.")


def _comparison(data: Mapping[str, object]) -> Comparison:
    if data["op"] not in list(Op):
        raise ConditionError(f"Use one of these to compare: {', '.join(Op)}.")
    found = Comparison(parse_operand(data["left"]), Op(str(data["op"])), parse_operand(data["right"]))
    sides = (found.left, found.right)
    if all(isinstance(side, Number) for side in sides):
        raise ConditionError("Two numbers are always the same. Compare with a price, indicator or measure.")
    if found.op in _CROSSINGS and any(isinstance(side, MeasureValue) for side in sides):
        raise ConditionError("A measure has no value for the bar before, so it cannot cross.")
    return found


def parse_operand(data: object) -> Operand:
    if isinstance(data, Mapping):
        kinds = [kind for kind in ("indicator", "price", "measure") if kind in data]
        if len(kinds) == 1 and all(isinstance(key, str) for key in data):
            rest = {key: value for key, value in data.items() if key != kinds[0]}
            return _READERS[kinds[0]](data[kinds[0]], rest)
        raise ConditionError("A value is one of 'indicator', 'price', 'measure' or a number.")
    if isinstance(data, str) and _PARAMETER.fullmatch(data):
        return Number(data)
    return Number(_number(data))


def _number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise ConditionError("A number or a parameter name such as '$limit' is needed.")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ConditionError("A number is needed.")
    return number


def _name(value: object) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ConditionError("A name has small letters, digits and '_'.")
    return value


def _price(name: object, rest: Mapping[str, object]) -> Operand:
    if name not in _COLUMNS or rest:
        raise ConditionError(f"A price is one of: {', '.join(_COLUMNS)}.")
    return PriceValue(str(name))


def _indicator(name: object, rest: Mapping[str, object]) -> Operand:
    others = dict(rest)
    output, version = others.pop("output", "value"), others.pop("version", None)
    if version is not None and not isinstance(version, str):
        raise ConditionError("The version of an indicator is text.")
    parameters = tuple(sorted((_name(key), _scalar(value)) for key, value in others.items()))
    return IndicatorValue(_name(name), parameters, _name(output), version)


def _scalar(value: object) -> Scalar:
    if isinstance(value, bool | int):
        return value
    if isinstance(value, float | Decimal):
        return _number(value)
    if not isinstance(value, str) or (value.startswith("$") and not _PARAMETER.fullmatch(value)):
        raise ConditionError("A parameter is a number, text, or a name such as '$fast'.")
    return value


def _measure(name: object, rest: Mapping[str, object]) -> Operand:
    if not set(rest) <= {"field", "benchmark", "model"}:
        raise ConditionError("A measure has only 'field', 'benchmark' and 'model'.")
    benchmark = _id(rest.get("benchmark"), "The benchmark is not the ID of an instrument.")
    model = _id(rest.get("model"), "This is not the ID of a model.")
    return MeasureValue(_name(name), _name(rest.get("field", "value")), benchmark, model)


def _id(value: object, problem: str) -> UUID | None:
    try:
        return None if value is None else UUID(str(value))
    except ValueError:
        raise ConditionError(problem) from None


_READERS = {"indicator": _indicator, "price": _price, "measure": _measure}


def to_json(condition: Condition) -> dict[str, object]:
    if isinstance(condition, Group):
        return {condition.how: [to_json(part) for part in condition.parts]}
    left, right = operand_to_json(condition.left), operand_to_json(condition.right)
    return {"left": left, "op": str(condition.op), "right": right}


def operand_to_json(item: Operand) -> object:
    if isinstance(item, Number):
        return item.value if isinstance(item.value, str) else _plain(item.value)
    if isinstance(item, PriceValue):
        return {"price": item.column}
    if isinstance(item, MeasureValue):
        benchmark = {"benchmark": str(item.benchmark)} if item.benchmark else {}
        model = {"model": str(item.model)} if item.model else {}
        return {"measure": item.name, "field": item.field, **benchmark, **model}
    fixed = {"version": item.version} if item.version else {}
    parameters = {name: _plain(value) for name, value in item.parameters}
    return {"indicator": item.name, "output": item.output, **fixed, **parameters}


def _plain(value: Scalar) -> int | float | str | bool:
    if not isinstance(value, Decimal):
        return value
    return int(value) if value == value.to_integral_value() else float(value)


# ---- walking through the tree ----


def comparisons(condition: Condition) -> list[Comparison]:
    if isinstance(condition, Comparison):
        return [condition]
    return [found for part in condition.parts for found in comparisons(part)]


def operands(condition: Condition) -> list[Operand]:
    """Every value once, in the order of the text."""
    found = [side for item in comparisons(condition) for side in (item.left, item.right)]
    return list(dict.fromkeys(found))


def _change(condition: Condition, new: Mapping[Operand, Operand]) -> Condition:
    if isinstance(condition, Group):
        return Group(condition.how, tuple(_change(part, new) for part in condition.parts))
    left, right = (new.get(side, side) for side in (condition.left, condition.right))
    return Comparison(left, condition.op, right)


def bind(condition: Condition, values: Mapping[str, Scalar]) -> Condition:
    """Put the values of the parameters in the place of their names."""
    return _change(condition, {item: bind_operand(item, values) for item in operands(condition)})


def bind_operand(item: Operand, values: Mapping[str, Scalar]) -> Operand:
    def value(name: Scalar) -> Scalar:
        if not isinstance(name, str) or not name.startswith("$"):
            return name
        if name[1:] not in values:
            raise ConditionError(f"The parameter {name[1:]} has no value.")
        return values[name[1:]]

    if isinstance(item, Number) and isinstance(item.value, str):
        found = value(item.value)
        if isinstance(found, bool | str):
            raise ConditionError(f"The parameter {item.value[1:]} is not a number.")
        return Number(Decimal(found))
    if isinstance(item, IndicatorValue):
        return replace(item, parameters=tuple((name, value(given)) for name, given in item.parameters))
    return item


# ---- answers ----


@dataclass(frozen=True, slots=True)
class Reading:
    now: float | None
    before: float | None = None
    """The bar before. Only prices, indicators and numbers have it."""
    reason: str = ""
    delayed: bool = False


@dataclass(frozen=True, slots=True)
class View:
    """What is known about one instrument at one moment."""

    instrument_id: UUID
    as_of: datetime
    bars: Bars
    source: str
    prices: str
    behind: int = 0
    """How many finished bars are missing at the end."""
    problem: str = ""


@dataclass(frozen=True, slots=True)
class Checked:
    text: str
    left: float | None
    right: float | None
    met: bool | None


@dataclass(frozen=True, slots=True)
class Answer:
    instrument_id: UUID
    as_of: datetime
    met: bool | None
    """None means unknown. It never counts as true."""
    checks: tuple[Checked, ...]
    reason: str
    delayed: bool
    bar_time: datetime | None
    rank_value: float | None = None


def judge(condition: Condition, readings: Mapping[Operand, Reading]) -> bool | None:
    if isinstance(condition, Comparison):
        return _compare(condition, readings)
    found = [judge(part, readings) for part in condition.parts]
    decides = condition.how == "any"  # one "true" is enough for "any", one "false" for "all"
    if decides in found:
        return decides
    return None if None in found else not decides


def _reading(item: Operand, readings: Mapping[Operand, Reading]) -> Reading:
    if isinstance(item, Number) and isinstance(item.value, Decimal):
        return Reading(float(item.value), float(item.value))
    return readings.get(item, Reading(None))


def _compare(item: Comparison, readings: Mapping[Operand, Reading]) -> bool | None:
    left, right = _reading(item.left, readings), _reading(item.right, readings)
    if left.now is None or right.now is None:
        return None
    match item.op:
        case Op.ABOVE:
            return left.now > right.now
        case Op.AT_LEAST:
            return left.now >= right.now
        case Op.BELOW:
            return left.now < right.now
        case Op.AT_MOST:
            return left.now <= right.now
    if left.before is None or right.before is None:
        return None
    if item.op is Op.CROSSES_ABOVE:
        return left.before <= right.before and left.now > right.now
    return left.before >= right.before and left.now < right.now


@dataclass(slots=True)
class _Work:
    """One instrument while it is being answered."""

    view: View
    bars: Bars
    readings: dict[Operand, Reading] = field(default_factory=dict)


class ConditionEngine:
    """Scans and strategies use this one class, so the same conditions give the same answer."""

    def __init__(self, indicators: IndicatorReader, measures: MeasureReader) -> None:
        self._indicators = indicators
        self._measures = measures

    @property
    def measure_names(self) -> frozenset[str]:
        return self._measures.names

    async def prepare(self, condition: Condition) -> Condition:
        """Refuse what does not exist, and fix the version of every indicator."""
        return _change(condition, {item: await self.prepare_operand(item) for item in operands(condition)})

    async def prepare_operand(self, item: Operand) -> Operand:
        if isinstance(item, Number) and isinstance(item.value, str):
            raise ConditionError(f"The parameter {item.value[1:]} has no value.")
        if isinstance(item, MeasureValue):
            if item.name not in self._measures.names:
                raise ConditionError(f"There is no measure called {item.name}.")
            if (item.name == "rotation") != (item.benchmark is not None):
                raise ConditionError("Rotation needs a benchmark, and no other measure has one.")
            if (item.name == "model") != (item.model is not None):
                raise ConditionError(
                    "The measure 'model' needs the ID of a model, and no other measure has one."
                )
        if not isinstance(item, IndicatorValue):
            return item
        info = await self._indicators.info(item.name, item.version)
        if item.output not in info.outputs:
            raise ConditionError(f"{item.name} has only these outputs: {', '.join(info.outputs)}.")
        complete = info.space.check(dict(item.parameters))
        return replace(item, parameters=tuple(sorted(complete.items())), version=info.version)

    async def fix(self, condition: Condition, values: Mapping[str, Scalar]) -> Condition:
        """Check it with these values, and fix the versions. The names of parameters stay."""
        return _change(
            condition, {item: await self.fix_operand(item, values) for item in operands(condition)}
        )

    async def fix_operand(self, item: Operand, values: Mapping[str, Scalar]) -> Operand:
        ready = await self.prepare_operand(bind_operand(item, values))
        if isinstance(item, IndicatorValue) and isinstance(ready, IndicatorValue):
            return replace(item, version=ready.version)
        return item

    async def bars_needed(self, condition: Condition, *others: Operand) -> int:
        """Every value begins at the same bar for everyone who asks. A smoothed value depends on that."""
        names = {
            (item.name, item.version)
            for item in (*operands(condition), *others)
            if isinstance(item, IndicatorValue)
        }
        warmups = [(await self._indicators.info(*name)).warmup_bars for name in names]
        return max(warmups, default=1) + SETTLING_BARS

    async def answer(
        self, condition: Condition, views: Sequence[View], *, rank_by: Operand | None = None
    ) -> list[Answer]:
        return [answer async for answer in self.stream(condition, views, rank_by=rank_by)]

    async def stream(
        self, condition: Condition, views: Sequence[View], *, rank_by: Operand | None = None
    ) -> AsyncIterator[Answer]:
        """`condition` comes from `prepare`. Measures are read last, and only if they can matter."""
        extra = () if rank_by is None else (rank_by,)
        needed = await self.bars_needed(condition, *extra)
        jobs = [_Work(view, _last(view.bars, needed)) for view in views]
        await self._read_prices([*operands(condition), *extra], jobs)
        wanted = [item for item in operands(condition) if isinstance(item, MeasureValue)]
        for job in jobs:
            met = judge(condition, job.readings)
            if met is None and wanted:
                await self._read_measures(wanted, job)
                met = judge(condition, job.readings)
            if met and isinstance(rank_by, MeasureValue) and rank_by not in job.readings:
                await self._read_measures([rank_by], job)
            yield _answer(condition, job, met, rank_by)

    async def over_time(self, condition: Condition, view: View) -> Line:
        """The answer after every bar: 1 is true, 0 is false, and not a number is unknown.

        Only for a fast first look at research. Prices and indicators are possible, measures are not.
        """
        lines: dict[Operand, Line] = {}
        for item in operands(condition):
            lines[item] = await self._line(item, view.bars)
        return _judge_all(condition, lines)

    async def _line(self, item: Operand, bars: Bars) -> Line:
        if isinstance(item, Number) and isinstance(item.value, Decimal):
            return np.full(len(bars), float(item.value))
        if isinstance(item, PriceValue):
            found: Line = getattr(bars, item.column)
            return found
        if not isinstance(item, IndicatorValue):
            raise ConditionError(f"Only prices and indicators can be used here, and {item} is neither.")
        (values,) = await self._indicators.compute_many(
            item.name, dict(item.parameters), [bars], version=item.version
        )
        return _output(values, item)

    async def _read_prices(self, wanted: Sequence[Operand], jobs: Sequence[_Work]) -> None:
        usable = []
        for job in jobs:
            problem = _bar_problem(job.view)
            if not problem:
                usable.append(job)
            for item in wanted:
                if isinstance(item, PriceValue | IndicatorValue):
                    job.readings[item] = Reading(None, reason=problem)
                if isinstance(item, PriceValue) and not problem:
                    job.readings[item] = _newest(getattr(job.bars, item.column), str(item), job.view)
        groups: dict[tuple[object, ...], list[IndicatorValue]] = {}
        for item in dict.fromkeys(wanted):
            if isinstance(item, IndicatorValue):
                groups.setdefault((item.name, item.version, item.parameters), []).append(item)
        for items in groups.values():
            if usable:
                await self._read_indicator(items, usable)

    async def _read_indicator(self, items: Sequence[IndicatorValue], jobs: Sequence[_Work]) -> None:
        """All outputs of one indicator, for many instruments at once."""
        first = items[0]
        try:
            found = await self._indicators.compute_many(
                first.name, dict(first.parameters), [job.bars for job in jobs], version=first.version
            )
        except AppError as error:
            if len(jobs) > 1:  # find the ones that cause it, and keep the others
                middle = len(jobs) // 2
                await self._read_indicator(items, jobs[:middle])
                await self._read_indicator(items, jobs[middle:])
                return
            for item in items:
                jobs[0].readings[item] = Reading(None, reason=str(error))
            return
        for job, values in zip(jobs, found, strict=True):
            for item in items:
                job.readings[item] = _newest(_output(values, item), str(item), job.view)

    async def _read_measures(self, wanted: Collection[MeasureValue], job: _Work) -> None:
        try:
            found = await self._measures.read(job.view.instrument_id, wanted, job.view)
        except AppError as error:
            job.readings.update({item: Reading(None, reason=str(error)) for item in wanted})
            return
        for item in wanted:
            measure = found.get(item)
            if measure is None:
                job.readings[item] = Reading(None, reason=f"{item} is not known")
                continue
            value = getattr(measure, item.field, None) if item.field in ("value", "signal") else None
            if item.field not in ("value", "signal"):
                value = measure.details.get(item.field)
            if isinstance(value, bool | str) or value is None or not isfinite(value):
                job.readings[item] = Reading(None, reason=measure.reason or f"{item} has no value")
            else:
                job.readings[item] = Reading(float(value), delayed=measure.delayed)


def _judge_all(condition: Condition, lines: Mapping[Operand, Line]) -> Line:
    if isinstance(condition, Comparison):
        return _compare_all(condition.op, lines[condition.left], lines[condition.right])
    parts = np.array([_judge_all(part, lines) for part in condition.parts])
    decides = 1.0 if condition.how == "any" else 0.0
    rest = np.where(np.isnan(parts).any(axis=0), np.nan, 1 - decides)
    return np.where((parts == decides).any(axis=0), decides, rest)


def _compare_all(op: Op, left: Line, right: Line) -> Line:
    left, right = (np.where(np.isfinite(line), line, np.nan) for line in (left, right))
    unknown = np.isnan(left) | np.isnan(right)
    simple = {
        Op.ABOVE: np.greater,
        Op.AT_LEAST: np.greater_equal,
        Op.BELOW: np.less,
        Op.AT_MOST: np.less_equal,
    }
    if op in simple:
        return np.where(unknown, np.nan, simple[op](left, right))
    before_left, before_right = (np.concatenate(([np.nan], line[:-1])) for line in (left, right))
    unknown |= np.isnan(before_left) | np.isnan(before_right)
    if op is Op.CROSSES_ABOVE:
        met = (before_left <= before_right) & (left > right)
    else:
        met = (before_left >= before_right) & (left < right)
    return np.where(unknown, np.nan, met)


def _last(bars: Bars, count: int) -> Bars:
    if len(bars) <= count:
        return bars
    return Bars(*(getattr(bars, name)[-count:] for name in ("time", *_COLUMNS)))


def _bar_problem(view: View) -> str:
    if view.problem:
        return view.problem
    if not len(view.bars):
        return "there are no prices"
    if view.behind > MAX_BEHIND:
        return f"the prices are old; {view.behind} finished bars are missing"
    return ""


def _output(values: Values, item: IndicatorValue) -> Line:
    return values[item.output]


def _newest(line: Line, name: str, view: View) -> Reading:
    now, before = (
        float(line[place]) if len(line) >= -place and isfinite(line[place]) else None for place in (-1, -2)
    )
    reason = f"there are too few bars for {name}" if now is None else ""
    return Reading(now, before, reason, delayed=view.behind > 0)


def _answer(condition: Condition, job: _Work, met: bool | None, rank_by: Operand | None) -> Answer:
    readings = job.readings
    checks = []
    for item in comparisons(condition):
        left, right = _reading(item.left, readings), _reading(item.right, readings)
        checks.append(Checked(str(item), left.now, right.now, _compare(item, readings)))
    unknown = [reading.reason for reading in readings.values() if reading.now is None and reading.reason]
    if met is None and not unknown:
        unknown = ["there is no bar before this one"]
    newest = job.bars.time[-1] if len(job.bars) else None
    return Answer(
        job.view.instrument_id,
        job.view.as_of,
        met,
        tuple(checks),
        "; ".join(dict.fromkeys(unknown)) if met is None else "",
        delayed=any(reading.delayed for reading in readings.values()),
        bar_time=None if newest is None else datetime.fromtimestamp(float(newest), job.view.as_of.tzinfo),
        rank_value=None if rank_by is None else _reading(rank_by, readings).now,
    )
