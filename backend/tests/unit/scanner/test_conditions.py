"""The condition tree that scans and strategies share."""

import json
from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest

from quantdesk.indicators.builtin import BUILT_IN
from quantdesk.indicators.errors import CustomCodeError, IndicatorError
from quantdesk.indicators.models import Bars, IndicatorInfo, Values
from quantdesk.indicators.registry import Registry
from quantdesk.scanner.conditions import (
    MAX_COMPARISONS,
    MAX_DEPTH,
    SETTLING_BARS,
    Condition,
    ConditionEngine,
    MeasureValue,
    Reading,
    View,
    bind,
    judge,
    operands,
    parse,
    to_json,
)
from quantdesk.scanner.errors import ConditionError
from quantdesk.volatility.models import Measure, Quality

NOW = datetime(2026, 3, 2, 22, tzinfo=UTC)
CROSS = {
    "all": [
        {
            "left": {"indicator": "sma", "period": "$fast"},
            "op": ">",
            "right": {"indicator": "sma", "period": "$slow"},
        }
    ]
}  # fmt: skip
PRICE = {"price": "close"}


def compare(left: object, op: str, right: object) -> dict[str, object]:
    return {"left": left, "op": op, "right": right}


class Indicators:
    """The real built-in indicators, without a database."""

    def __init__(self) -> None:
        self.registry = Registry(BUILT_IN)
        self.longest = 0
        self.refuses: float | None = None

    async def info(self, name: str, version: str | None = None) -> IndicatorInfo:
        i = self.registry.get(name)
        return IndicatorInfo(i.name, i.version, i.title, i.space, i.outputs, i.warmup_bars, custom=False)

    async def compute(self, *_: Any, **__: Any) -> Values:
        raise NotImplementedError

    async def compute_many(
        self, name: str, parameters: Mapping[str, object], series: Any, *, version: str | None = None
    ) -> list[Values]:
        assert version == "1", "the version must be fixed"
        self.longest = max(self.longest, *(len(bars) for bars in series))
        if any(self.refuses in bars.close for bars in series):
            raise CustomCodeError("The code was stopped.")
        return [self.registry.compute(name, parameters, bars) for bars in series]


class Measures:
    names = frozenset({"risk_premium", "rotation", "model"})

    def __init__(self, value: float | None = 0.8, quality: Quality = Quality.GOOD) -> None:
        self.value, self.quality, self.asked = value, quality, 0

    async def read(
        self, instrument_id: UUID, wanted: Collection[MeasureValue], view: View
    ) -> dict[MeasureValue, Measure]:
        self.asked += 1
        reason = "" if self.value is not None else "no option quotes"
        details = {"percentile": self.value, "reading": "text"}
        item = Measure(
            "risk_premium", self.value, self.value, view.as_of, view.as_of, "sample", 1, self.quality,
            date(2026, 3, 2), reason, details,
        )  # fmt: skip
        return dict.fromkeys(wanted, item)


def view(closes: list[float], **changes: Any) -> View:
    line = np.array(closes, dtype=np.float64)
    start = (NOW - timedelta(days=len(closes))).timestamp()
    time = start + 86400.0 * np.arange(len(closes))
    values: dict[str, Any] = {
        "instrument_id": uuid4(),
        "as_of": NOW,
        "bars": Bars(time, line, line, line, line, line),
    }
    values |= {"source": "sample", "prices": "raw"}
    return View(**(values | changes))


def walk(count: int, seed: int = 1) -> list[float]:
    steps = np.random.default_rng(seed).normal(0, 0.01, count)
    return list((100 * np.exp(np.cumsum(steps))).tolist())


async def met(data: object, *views: View, measures: Measures | None = None) -> list[bool | None]:
    engine = ConditionEngine(Indicators(), measures or Measures())
    condition = await engine.prepare(parse(data))
    return [answer.met for answer in await engine.answer(condition, views)]


# ---- reading the format ----


def test_the_example_of_the_design_document() -> None:
    condition = parse(CROSS)
    assert parse(json.loads(json.dumps(to_json(condition)))) == condition
    bound = bind(condition, {"fast": 20, "slow": 100})
    assert "$" not in json.dumps(to_json(bound))
    assert str(bound) == "sma(period=20) > sma(period=100)"


@pytest.mark.parametrize(
    "data",
    [
        {},
        [],
        "sma > 5",
        {"all": []},
        {"all": "x"},
        {"all": [compare(PRICE, ">", 1)], "any": [compare(PRICE, ">", 1)]},
        {"none": [compare(PRICE, ">", 1)]},
        compare(PRICE, "=", 1),
        compare(PRICE, ">", None),
        compare(PRICE, ">", True),
        compare(PRICE, ">", float("nan")),
        compare(PRICE, ">", "5"),
        compare(1, ">", 2),
        compare({"price": "bid"}, ">", 1),
        compare({"price": "close", "x": 1}, ">", 1),
        compare({"indicator": "sma", "measure": "x"}, ">", 1),
        compare({"indicator": 5}, ">", 1),
        compare({"indicator": "sma", "period": [1]}, ">", 1),
        compare({"measure": "risk_premium", "benchmark": "x"}, ">", 1),
        compare({"measure": "model", "model": "x"}, ">", 1),
        compare({"measure": "risk_premium", "field": "__class__"}, ">", 1),
        compare({"measure": "risk_premium"}, "crosses_above", 1),
        compare(PRICE, ">", 1) | {"extra": 1},
        {"left": PRICE, "op": ">"},
        compare({"indicator": "sma", "period": "$"}, ">", 1),
    ],
)
def test_mistakes_are_refused(data: object) -> None:
    with pytest.raises(ConditionError):
        parse(data)


async def test_a_model_is_named_by_its_id() -> None:
    known = compare({"measure": "model", "model": str(UUID(int=5))}, ">", 0.5)
    condition = parse(known)
    assert parse(json.loads(json.dumps(to_json(condition)))) == condition
    assert "00000005" in json.dumps(to_json(condition))
    assert await met(known, view([1.0])) == [True]
    for wrong in ({"measure": "model"}, {"measure": "risk_premium", "model": str(UUID(int=5))}):
        with pytest.raises(ConditionError, match="needs the ID of a model"):
            await met(compare(wrong, ">", 0.5), view([1.0]))


def test_a_tree_cannot_be_endless() -> None:
    deep: dict[str, object] = compare(PRICE, ">", 1)
    for _ in range(MAX_DEPTH):
        deep = {"all": [deep]}
    parse(deep)
    with pytest.raises(ConditionError, match="deep"):
        parse({"all": [deep]})
    many = [compare(PRICE, ">", number) for number in range(MAX_COMPARISONS + 1)]
    parse({"all": many[1:]})
    with pytest.raises(ConditionError, match="many"):
        parse({"any": [{"all": many[:20]}, {"all": many[20:]}]})


def test_every_name_needs_a_value() -> None:
    with pytest.raises(ConditionError, match="slow"):
        bind(parse(CROSS), {"fast": 20})
    limit = parse(compare(PRICE, ">=", "$limit"))
    assert bind(limit, {"limit": D("0.10")}) == parse(compare(PRICE, ">=", 0.1))
    with pytest.raises(ConditionError, match="limit"):
        bind(limit, {"limit": "text"})


# ---- true, false and unknown ----

T, F, U = 2.0, 0.0, None


def group(how: str, values: list[float | None]) -> tuple[Condition, dict[Any, Reading]]:
    condition = parse({how: [compare({"measure": f"m{n}"}, ">", 1) for n in range(len(values))]})
    readings = {
        item: Reading(values[int(item.name[1:])])
        for item in operands(condition)
        if isinstance(item, MeasureValue)
    }
    return condition, readings


@pytest.mark.parametrize(
    ("how", "values", "expected"),
    [
        ("all", [T, T], True), ("all", [T, F], False), ("all", [T, U], None), ("all", [F, U], False),
        ("any", [F, F], False), ("any", [T, F], True), ("any", [T, U], True), ("any", [F, U], None),
    ],
)  # fmt: skip
def test_unknown_is_neither_true_nor_false(
    how: str, values: list[float | None], expected: bool | None
) -> None:
    assert judge(*group(how, values)) is expected


@pytest.mark.parametrize(
    ("op", "right", "expected"),
    [(">", 100, False), (">=", 100, True), ("<", 100, False), ("<=", 100, True), (">", 99.99, True)],
)
async def test_the_comparisons(op: str, right: float, expected: bool) -> None:
    assert await met(compare(PRICE, op, right), view([90, 100])) == [expected]


async def test_a_crossing_happens_once() -> None:
    above, below = compare(PRICE, "crosses_above", 100), compare(PRICE, "crosses_below", 100)
    views = [view([99, 101]), view([101, 102]), view([100, 101]), view([101, 99]), view([101])]
    assert await met(above, *views) == [True, False, True, False, None]
    assert await met(below, *views) == [False, False, False, True, None]


# ---- values ----


async def test_against_a_slow_calculation_by_hand() -> None:
    data = bind(parse(CROSS), {"fast": 5, "slow": 20})
    engine = ConditionEngine(Indicators(), Measures())
    views = [view(walk(60, seed)) for seed in range(40)]
    answers = await engine.answer(await engine.prepare(data), views)
    for item, answer in zip(views, answers, strict=True):
        closes = item.bars.close
        fast, slow = sum(closes[-5:]) / 5, sum(closes[-20:]) / 20
        assert answer.met == (fast > slow)
        assert (answer.checks[0].left, answer.checks[0].right) == pytest.approx((fast, slow))
    assert {answer.met for answer in answers} == {True, False}


async def test_the_answer_does_not_depend_on_who_asks() -> None:
    """A strategy asks for one share with a long history. A scan asks for many with a short one.

    An exponential average depends on where it begins, so both must begin at the same bar.
    """
    data = parse(compare({"indicator": "ema", "period": 300}, ">", {"indicator": "adx", "output": "plus"}))
    indicators = Indicators()
    engine = ConditionEngine(indicators, Measures())
    condition = await engine.prepare(data)
    needed = await engine.bars_needed(condition)
    assert needed == 800 + SETTLING_BARS
    closes = [walk(3000, seed) for seed in range(3)]
    short = await engine.answer(condition, [view(line[-needed:]) for line in closes])
    assert indicators.longest == needed
    for line, answer in zip(closes, short, strict=True):
        (alone,) = await engine.answer(condition, [view(line)])
        assert (alone.checks[0].left, alone.checks[0].right) == (
            answer.checks[0].left,
            answer.checks[0].right,
        )
    assert indicators.longest == needed


async def test_too_few_bars_and_old_prices_are_unknown() -> None:
    sma = compare({"indicator": "sma", "period": 20}, ">", 0)
    engine = ConditionEngine(Indicators(), Measures())
    condition = await engine.prepare(parse(sma))
    views = [
        view(walk(19)),
        view(walk(30), behind=2),
        view(walk(30), behind=1),
        view([], problem="there are no prices"),
        view([]),
    ]
    few, old, late, none, empty = await engine.answer(condition, views)
    assert [few.met, old.met, late.met, none.met, empty.met] == [None, None, True, None, None]
    assert "old" in old.reason
    assert (late.delayed, few.delayed) == (True, False)
    assert "no prices" in none.reason
    assert few.reason
    assert empty.reason


# ---- measures ----


async def test_measures_and_their_fields() -> None:
    def premium(field: str) -> dict[str, object]:
        return compare({"measure": "risk_premium", "field": field}, ">", 0.7)

    for field in ("value", "signal", "percentile"):
        assert await met(premium(field), view([1])) == [True]
    assert await met(premium("reading"), view([1])) == [None]  # it is no number
    assert await met(premium("other"), view([1])) == [None]
    assert await met(premium("value"), view([1]), measures=Measures(None)) == [None]


async def test_a_slow_measure_is_read_only_when_it_can_matter() -> None:
    measures = Measures()
    both = [compare(PRICE, ">", 50), compare({"measure": "risk_premium"}, ">", 0.5)]
    assert await met({"all": both}, view([40]), view([60]), measures=measures) == [False, True]
    assert measures.asked == 1
    assert await met({"any": both}, view([40]), view([60]), measures=measures) == [True, True]
    assert measures.asked == 2


async def test_a_late_measure_is_marked_and_its_reason_is_kept() -> None:
    engine = ConditionEngine(Indicators(), Measures(quality=Quality.LATE))
    condition = await engine.prepare(parse(compare({"measure": "risk_premium"}, ">", 0.5)))
    (answer,) = await engine.answer(condition, [view([1])])
    assert (answer.met, answer.delayed) == (True, True)
    engine = ConditionEngine(Indicators(), Measures(None))
    (answer,) = await engine.answer(condition, [view([1])])
    assert "no option quotes" in answer.reason


# ---- preparing ----


@pytest.mark.parametrize(
    "operand",
    [
        {"indicator": "nothing"},
        {"indicator": "sma", "period": 1},
        {"indicator": "sma", "length": 5},
        {"indicator": "sma", "output": "upper"},
        {"indicator": "sma", "period": "$fast"},
        {"measure": "nothing"},
        {"measure": "rotation"},
    ],
)
async def test_what_does_not_exist_is_refused_before_the_start(operand: dict[str, object]) -> None:
    engine = ConditionEngine(Indicators(), Measures())
    with pytest.raises((ConditionError, IndicatorError, ValueError, Exception)) as problem:
        await engine.prepare(parse(compare(operand, ">", 1)))
    assert hasattr(problem.value, "code"), problem.value


async def test_one_bad_instrument_does_not_stop_the_others() -> None:
    indicators = Indicators()
    indicators.refuses = 13.0
    engine = ConditionEngine(indicators, Measures())
    condition = await engine.prepare(parse(compare({"indicator": "sma", "period": 2}, ">", 0)))
    good, bad, last = await engine.answer(condition, [view([1, 2]), view([13, 2]), view([3, 4])])
    assert (good.met, bad.met, last.met) == (True, None, True)
    assert "stopped" in bad.reason
