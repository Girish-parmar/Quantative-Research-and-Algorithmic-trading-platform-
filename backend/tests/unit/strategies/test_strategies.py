"""The saved format, the compiler, the fixed order of checks, adjustments, options and approval states."""

import json
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import numpy as np
import pytest

from quantdesk.core.domain import Mode, Side
from quantdesk.indicators.builtin import BUILT_IN
from quantdesk.indicators.models import Bars, IndicatorInfo, Values
from quantdesk.indicators.registry import Registry
from quantdesk.instruments.errors import InstrumentError
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.scanner.conditions import MeasureValue, View
from quantdesk.sizing.models import VolatilityTarget
from quantdesk.strategies.adjustments import may_fire
from quantdesk.strategies.compiler import Compiler, stop_distance
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.evaluator import Evaluator, choose
from quantdesk.strategies.lifecycle import State, check_move
from quantdesk.strategies.models import (
    Emergency,
    Fired,
    Holding,
    Moment,
    OptionQuote,
    Outcome,
    Past,
    Ready,
    StepKind,
)
from quantdesk.strategies.schema import Adjustment, OptionLeg, read
from quantdesk.volatility.models import Measure, Quality

NOW = datetime(2026, 3, 2, 22, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
ACME, OTHER, MINI = (
    Instrument(uuid4(), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), START),
    Instrument(uuid4(), Kind.ETF, "OTHR", "NYSE", "USD", D(1), D("0.01"), START),
    Instrument(uuid4(), Kind.FUTURE, "/ESM6", "CME", "USD", D(5), D("0.25"), START, expiry=date(2026, 6, 19)),
)
KNOWN = {item.symbol: item for item in (ACME, OTHER, MINI)}
DESIGN = Path(__file__).resolve().parents[4] / "docs" / "LOW_LEVEL_DESIGN.md"


def compare(left: object, op: str, right: object) -> dict[str, object]:
    return {"left": left, "op": op, "right": right}


PRICE = {"price": "close"}
LOSS = {"measure": "position_loss_pct"}


def simple(**changes: object) -> dict[str, Any]:
    """Buy above 100, leave below 90, halve after a loss of 3%, close everything at 5%."""
    rules: dict[str, Any] = {
        "id": "main",
        "entry": compare(PRICE, ">", 100),
        "legs": [{"kind": "share", "side": "buy"}],
        "sizing": {"method": "share_of_equity", "share": 0.1},
        "adjustments": [
            {
                "id": "halve", "mode": "once", "when": compare(LOSS, ">=", 0.03),
                "action": {"type": "reduce", "fraction": 0.5},
            }
        ],
        "exit": compare(PRICE, "<", 90),
    }  # fmt: skip
    document: dict[str, Any] = {
        "schema_version": 1, "name": "Simple", "universe": ["ACME", "OTHR"], "timeframe": "1d",
        "data": {"source": "sample", "prices": "raw"}, "sets": [rules],
        "universal_exit": compare({"measure": "strategy_loss_pct"}, ">=", 0.05),
        "limits": {"max_entries_per_day": 5},
    }  # fmt: skip
    for name, value in changes.items():
        (rules if name in {"entry", "legs", "sizing", "adjustments", "exit", "stop_loss_pct"} else document)[
            name
        ] = value
    return document


class Indicators:
    def __init__(self) -> None:
        self.registry = Registry(BUILT_IN)

    async def info(self, name: str, version: str | None = None) -> IndicatorInfo:
        i = self.registry.get(name)
        return IndicatorInfo(i.name, i.version, i.title, i.space, i.outputs, i.warmup_bars, custom=False)

    async def compute(self, *_: Any, **__: Any) -> Values:
        raise NotImplementedError

    async def compute_many(
        self, name: str, parameters: Mapping[str, object], series: Any, *, version: str | None = None
    ) -> list[Values]:
        return [self.registry.compute(name, parameters, bars) for bars in series]


class Measures:
    names = frozenset({"risk_premium"})

    async def read(
        self, instrument_id: UUID, wanted: Collection[MeasureValue], view: View
    ) -> dict[MeasureValue, Measure]:
        item = Measure("risk_premium", 0.8, 0.8, view.as_of, view.as_of, "sample", 1, Quality.GOOD)
        return dict.fromkeys(wanted, item)


class Instruments:
    async def from_symbol(self, source: Source, symbol: str, as_of: datetime) -> Instrument:
        if source is not Source.OWN or symbol not in KNOWN:
            raise InstrumentError("not known")
        return KNOWN[symbol]


class Events:
    def __init__(self, **found: datetime | Literal["none", "unknown"]) -> None:
        self._found = found

    async def next(
        self, instrument_id: UUID, kind: str, as_of: datetime
    ) -> datetime | Literal["none", "unknown"]:
        return self._found.get(kind, "none")


COMPILER = Compiler(Indicators(), Measures(), Instruments())  # type: ignore[arg-type]


async def ready(data: dict[str, Any], **values: object) -> Ready:
    document, ids = await COMPILER.fix(read(data), NOW)
    return await COMPILER.compile(document, ids, values)


def view(item: Instrument, *closes: float) -> View:
    line = np.array(closes, dtype=np.float64)
    time = (NOW - timedelta(days=len(closes))).timestamp() + 86400.0 * np.arange(len(closes))
    return View(item.id, NOW, Bars(time, line, line, line, line, line), "sample", "raw")


def held(result: str | None = "0", **changes: Any) -> Holding:
    values: dict[str, Any] = {
        "entry_id": uuid4(), "set_id": "main", "instrument_id": ACME.id,
        "opened_at": NOW - timedelta(days=3), "result": None if result is None else D(result),
    }  # fmt: skip
    return Holding(**(values | changes))


async def decide(
    data: dict[str, Any],
    *holdings: Holding,
    acme: Sequence[float] = (95, 95),
    other: Sequence[float] = (95, 95),
    past: Past | None = None,
    events: Events | None = None,
    **changes: Any,
) -> Outcome:
    moment = Moment(NOW, holdings, **changes)
    evaluator = Evaluator(Indicators(), Measures(), events or Events())
    views = [view(ACME, *acme), view(OTHER, *other)][: len(data["universe"])]
    return await evaluator.decide(await ready(data), moment, views, past or Past())


def kinds(outcome: Outcome) -> list[StepKind]:
    return [step.kind for step in outcome.steps]


# ---- the format ----


async def test_the_example_of_the_design_document_is_read_and_reopens_the_same() -> None:
    text = DESIGN.read_text().split("## 5. Strategy format")[1].split("```json")[1].split("```")[0]
    example = json.loads(text)
    example["universe"] = ["ACME"]
    found = read(example)
    again = read(json.loads(found.to_text()))
    assert again == found
    assert again.to_text() == found.to_text()
    seen = json.loads(found.to_text())
    assert seen["parameters"] == example["parameters"]
    assert seen["sets"][0]["sizing"] == {"method": "volatility_target", "target": 0.1}
    made = await ready(example, fast=30)
    assert made.values == {"fast": 30, "slow": 100}
    assert made.sets[0].sizing == VolatilityTarget(D("0.1"))
    assert "sma(period=30)" in str(made.sets[0].entry)


def option(**changes: object) -> dict[str, object]:
    leg = {
        "kind": "option", "side": "sell", "right": "put", "days_to_expiry": {"min": 25, "max": 45},
        "delta": 0.3,
    }  # fmt: skip
    return leg | changes


def adjustment(**changes: object) -> list[dict[str, object]]:
    rule: dict[str, object] = {
        "id": "a", "mode": "once", "when": compare(LOSS, ">", 0.1),
        "action": {"type": "add", "fraction": 0.5},
    }  # fmt: skip
    return [rule | changes]


BAD: list[tuple[dict[str, Any], str]] = [
    ({"schema_version": 2}, "schema_version"),
    ({"universe": []}, "universe"),
    ({"universe": ["ACME", "ACME"]}, "twice"),
    ({"universe": ["NOPE"]}, "NOPE is not known"),
    ({"universe": ["/ESM6"]}, "does not fit"),
    ({"unknown": 1}, "unknown"),
    ({"timeframe": "2d"}, "timeframe"),
    ({"entry": {"all": []}}, "condition"),
    ({"entry": compare({"indicator": "nope"}, ">", 1)}, "main.entry"),
    ({"entry": compare({"measure": "nope"}, ">", 1)}, "no measure"),
    ({"entry": compare(PRICE, ">", "$level")}, "level"),
    ({"entry": compare(LOSS, ">", 0)}, "no position yet"),
    ({"universal_exit": compare(LOSS, ">", 0)}, "whole strategy"),
    ({"universal_exit": compare(PRICE, ">", 5)}, "several symbols"),
    ({"parameters": {"x": {"type": "int", "default": 1, "min": 1, "max": 2, "step": 1}}}, "not used"),
    ({"parameters": {"x": {"type": "int", "default": 9, "min": 1, "max": 2, "step": 1}}}, "from 1 to 2"),
    ({"legs": [{"kind": "share", "side": "buy"}] * 2}, "one leg"),
    ({"legs": [{"kind": "share", "side": "buy"}, option()]}, "one leg"),
    ({"legs": [option(delta=1.2)]}, "delta"),
    ({"legs": [option(days_to_expiry={"min": 5, "max": 2})]}, "smallest number"),
    ({"sizing": {"method": "all_in"}}, "main.sizing"),
    ({"sizing": {"method": "share_of_equity", "share": "$x"}}, "x has no value"),
    ({"sizing": {"method": "risk_per_trade", "risk": 0.01}}, "stop_loss_pct"),
    ({"sizing": {"method": "share_of_equity", "share": float("inf")}}, "must have an end"),
    ({"sizing": {"method": "share_of_equity", "share": float("nan")}}, "must have an end"),
    ({"stop_loss_pct": 1.5}, "stop_loss_pct"),
    ({"adjustments": adjustment(mode="continuous")}, "max_times"),
    ({"adjustments": adjustment(max_times=2, minutes_between=5)}, "max_times"),
    ({"adjustments": adjustment(action={"type": "roll"})}, "rolled"),
    ({"adjustments": adjustment() * 2}, "twice"),
    ({"execution": {"method": "market"}}, "execution.method"),
    ({"execution": {"final_action": "market"}}, "final_action"),
    ({"limits": {"max_entries_per_day": 0}}, "max_entries_per_day"),
    ({"limits": {"max_entries_per_day": True, "extra": 1}}, "extra"),
]  # fmt: skip


@pytest.mark.parametrize(("changes", "message"), BAD)
async def test_a_mistake_is_named_with_its_place(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(StrategyError, match=message):
        await ready(simple(**changes))


@pytest.mark.parametrize("data", [None, [], "x", {"sets": 1}, {"name": "x" * 1000}])
def test_what_is_not_a_strategy_is_refused(data: object) -> None:
    with pytest.raises(StrategyError):
        read(data)


async def test_versions_of_indicators_are_written_down() -> None:
    document, _ = await COMPILER.fix(
        read(simple(entry=compare({"indicator": "sma", "period": 20}, ">", PRICE))), NOW
    )
    assert document.sets[0].entry["left"]["version"] == "1"


async def test_a_parameter_can_change_the_size() -> None:
    range_ = {"type": "decimal", "default": 0.1, "min": 0.05, "max": 0.5, "step": 0.05}
    data = simple(parameters={"part": range_}, sizing={"method": "share_of_equity", "share": "$part"})
    assert str((await ready(data, part="0.25")).sets[0].sizing) == "ShareOfEquity(share=Decimal('0.25'))"


async def test_the_stop_gives_the_distance_for_sizing_and_risk() -> None:
    item = (await ready(simple(stop_loss_pct=0.04))).sets[0].rule
    assert stop_distance(item, D(50)) == 2
    assert stop_distance((await ready(simple())).sets[0].rule, D(50)) is None


# ---- the order of checks: emergency, universal exit, exit, adjustment, entry ----


async def test_an_entry_exit_and_adjustment_each_by_itself() -> None:
    found = await decide(simple(), acme=(95, 101))
    assert [(s.kind, s.instrument_id, s.entry_id) for s in found.steps] == [(StepKind.ENTRY, ACME.id, None)]
    assert found.steps[0].checks[0].left == 101
    position = held()
    found = await decide(simple(), position, acme=(95, 89))
    assert [(s.kind, s.entry_id) for s in found.steps] == [(StepKind.EXIT, position.entry_id)]
    position = held("-0.03")
    found = await decide(simple(), position)
    assert [(s.kind, s.adjustment_id, s.number) for s in found.steps] == [(StepKind.ADJUSTMENT, "halve", 1)]
    assert kinds(await decide(simple(), held("-0.0299"))) == []


async def test_only_the_first_one_acts_on_a_position() -> None:
    """All of them are true at the same time."""
    bad = held("-0.10")
    everything: dict[str, Any] = {"acme": (95, 80), "other": (95, 101)}
    found = await decide(simple(), bad, result=D("-0.05"), emergency=Emergency.FLATTEN, **everything)
    assert kinds(found) == []
    found = await decide(simple(), bad, result=D("-0.05"), **everything)
    assert kinds(found) == [StepKind.UNIVERSAL_EXIT]
    found = await decide(simple(), bad, result=D("-0.04"), **everything)
    assert kinds(found) == [StepKind.EXIT, StepKind.ENTRY]  # the entry is for the other share
    assert found.steps[1].instrument_id == OTHER.id
    found = await decide(simple(), bad, result=D("-0.04"), other=(95, 101))
    assert kinds(found) == [StepKind.ADJUSTMENT, StepKind.ENTRY]


async def test_the_universal_exit_closes_everything_and_stops_entries() -> None:
    two = (held(), held(instrument_id=OTHER.id))
    assert kinds(await decide(simple(), *two, result=D("-0.06"))) == [StepKind.UNIVERSAL_EXIT] * 2
    assert kinds(await decide(simple(), result=D("-0.06"), acme=(95, 101))) == []


async def test_a_pause_allows_exits_and_reductions_only() -> None:
    paused: dict[str, Any] = {"emergency": Emergency.PAUSED}
    assert kinds(await decide(simple(), acme=(95, 101), **paused)) == []
    assert kinds(await decide(simple(), held(), acme=(95, 80), **paused)) == [StepKind.EXIT]
    assert kinds(await decide(simple(), held("-0.05"), **paused)) == [StepKind.ADJUSTMENT]
    adds = simple(adjustments=adjustment(when=compare(LOSS, ">", 0.01)))
    assert kinds(await decide(adds, held("-0.05"))) == [StepKind.ADJUSTMENT]
    assert kinds(await decide(adds, held("-0.05"), **paused)) == []


async def test_nothing_new_while_an_order_is_working() -> None:
    assert kinds(await decide(simple(), held("-0.5", busy=True), acme=(95, 80), result=D("-0.9"))) == []
    assert kinds(await decide(simple(), held("-0.5", busy=True), acme=(95, 80))) == []
    entering = frozenset({("main", ACME.id)})
    assert kinds(await decide(simple(), acme=(95, 101), entering=entering)) == []
    assert kinds(await decide(simple(), held(), acme=(95, 101))) == []  # it is already held


# ---- unknown never starts anything ----


async def test_what_is_not_known_starts_nothing_and_is_named() -> None:
    found = await decide(simple(), acme=(), other=(95, 101))
    assert [s.instrument_id for s in found.steps] == [OTHER.id]
    assert "there are no prices" in found.notes[0]
    found = await decide(simple(), acme=(95, 101), result=None)
    assert kinds(found) == []
    assert "universal exit cannot be checked" in found.notes[-1]
    found = await decide(simple(), held(None), acme=(95, 95))
    assert kinds(found) == []
    assert "halve is not known" in found.notes[0]


async def test_the_stop_acts_before_the_exit_rule() -> None:
    data = simple(stop_loss_pct=0.04)
    (step,) = (await decide(data, held("-0.04"))).steps
    assert (step.kind, step.reason) == (StepKind.EXIT, "stop loss")
    (step,) = (await decide(data, held("-0.039"))).steps
    assert step.kind is StepKind.ADJUSTMENT


async def test_days_held_and_days_to_expiry() -> None:
    late = simple(exit=compare({"measure": "days_held"}, ">=", 3))
    assert kinds(await decide(late, held())) == [StepKind.EXIT]
    assert kinds(await decide(late, held(opened_at=NOW - timedelta(days=2)))) == []
    near = simple(exit=compare({"measure": "days_to_expiry"}, "<=", 7))
    assert kinds(await decide(near, held(expiry=date(2026, 3, 9)))) == [StepKind.EXIT]
    assert kinds(await decide(near, held(expiry=date(2026, 3, 10)))) == []
    assert kinds(await decide(near, held())) == []  # shares do not expire


async def test_prices_of_another_moment_are_refused() -> None:
    evaluator, made = Evaluator(Indicators(), Measures(), Events()), await ready(simple())
    for views in ([view(ACME, 1)], [view(ACME, 1), view(MINI, 1)]):
        with pytest.raises(StrategyError, match="do not belong"):
            await evaluator.decide(made, Moment(NOW), views, Past())
    with pytest.raises(StrategyError, match="do not belong"):
        both = [view(ACME, 1), view(OTHER, 1)]
        await evaluator.decide(made, Moment(NOW + timedelta(days=1)), both, Past())


# ---- loops ----


async def test_enough_entries_today_stop_the_next_one() -> None:
    both: dict[str, Any] = {"acme": (95, 101), "other": (95, 101)}
    assert len((await decide(simple(), **both)).steps) == 2
    found = await decide(simple(), past=Past(entries_today=4), **both)
    assert len(found.steps) == 1
    assert "enough entries today" in found.notes[-1]
    assert kinds(await decide(simple(), past=Past(entries_today=5), **both)) == []


async def test_the_same_bar_never_opens_twice() -> None:
    (step,) = (await decide(simple(), acme=(95, 101))).steps
    past = Past(1, frozenset({("main", ACME.id, step.bar_time)}))
    assert kinds(await decide(simple(), acme=(95, 101), past=past)) == []


async def test_no_entry_while_the_exit_is_already_true() -> None:
    found = await decide(simple(exit=compare(PRICE, ">", 50)), acme=(95, 101))
    assert kinds(found) == []
    assert "exit is already true" in found.notes[0]


# ---- adjustments ----


def test_repair_once_and_continuous() -> None:
    once = Adjustment.model_validate(adjustment()[0])
    assert may_fire(once, None, NOW)
    assert not may_fire(once, Fired(1, NOW - timedelta(days=100)), NOW)
    again = Adjustment.model_validate(adjustment(mode="continuous", max_times=3, minutes_between=30)[0])
    assert may_fire(again, None, NOW)
    assert not may_fire(again, Fired(1, NOW - timedelta(minutes=29)), NOW)
    assert may_fire(again, Fired(2, NOW - timedelta(minutes=30)), NOW)
    assert not may_fire(again, Fired(3, NOW - timedelta(days=1)), NOW)


async def test_what_fired_before_is_remembered_for_each_position() -> None:
    position = held("-0.05")
    past = Past(adjustments={(position.entry_id, "halve"): Fired(1, NOW)})
    assert kinds(await decide(simple(), position, past=past)) == []
    assert kinds(await decide(simple(), held("-0.05"), past=past)) == [StepKind.ADJUSTMENT]


# ---- events ----


@pytest.mark.parametrize(
    ("found", "enters"),
    [
        ("none", True),
        ("unknown", False),
        (NOW + timedelta(days=2), False),
        (NOW + timedelta(days=3), True),
    ],
)
async def test_events_block_entries_and_an_unknown_date_too(
    found: datetime | Literal["none", "unknown"], enters: bool
) -> None:
    data = simple(events=[{"type": "earnings", "action": "block_entries", "days": 2}])
    outcome = await decide(data, acme=(95, 101), events=Events(earnings=found))
    assert bool(outcome.steps) is enters


async def test_leaving_before_an_event() -> None:
    data = simple(events=[{"type": "earnings", "action": "exit_before", "days": 1}])
    near, far = Events(earnings=NOW + timedelta(days=1)), Events(earnings=NOW + timedelta(days=2))
    assert kinds(await decide(data, held(), events=near)) == [StepKind.EXIT]
    assert kinds(await decide(data, held(), events=far)) == []
    assert kinds(await decide(data, held(), events=Events(earnings="unknown"))) == []


# ---- options ----


def quote(delta: str | None, days: int = 35, **changes: Any) -> OptionQuote:
    values: dict[str, Any] = {
        "instrument_id": uuid4(), "right": "put", "expiry": NOW.date() + timedelta(days=days),
        "strike": D(100), "bid": D("1.00"), "ask": D("1.10"), "delta": None if delta is None else D(delta),
    }  # fmt: skip
    return OptionQuote(**(values | changes))


def test_the_nearest_delta_within_the_days_is_chosen_with_its_prices() -> None:
    leg = OptionLeg.model_validate(option())
    best = quote("-0.31")
    others = [
        quote("-0.40"), quote("-0.30", days=24), quote("-0.30", days=46), quote("0.30", right="call"),
        quote("-0.30", bid=None), quote("-0.30", bid=D(0)), quote("-0.30", ask=D("0.5")), quote(None),
        quote("-0.31", days=30),
    ]  # fmt: skip
    (found,) = choose([leg], [*others, best], NOW)
    assert (found.instrument_id, found.side, found.bid, found.ask) == (
        best.instrument_id, Side.SELL, D("1.00"), D("1.10"),
    )  # fmt: skip
    with pytest.raises(StrategyError, match="No put fits"):
        choose([leg], others[1:8], NOW)
    with pytest.raises(StrategyError, match="same contract"):
        choose([leg, OptionLeg.model_validate(option(side="buy"))], [best], NOW)


# ---- approval states ----

ALLOWED = {
    ("draft", "tested"), ("draft", "retired"), ("tested", "validated"), ("tested", "retired"),
    ("validated", "paper"), ("validated", "retired"), ("paper", "awaiting_approval"), ("paper", "paused"),
    ("paper", "retired"), ("awaiting_approval", "paper"), ("awaiting_approval", "paused"),
    ("awaiting_approval", "retired"), ("live", "paused"), ("live", "retired"), ("paused", "paper"),
    ("paused", "retired"),
}  # fmt: skip


def test_every_change_of_state() -> None:
    for now in State:
        for new in State:
            if (now, new) in ALLOWED:
                check_move(now, new, "because")
                with pytest.raises(StrategyError, match="reason"):
                    check_move(now, new, " ")
            else:
                with pytest.raises(StrategyError):
                    check_move(now, new, "because")


def test_the_sample_is_not_shared_between_tests() -> None:
    assert simple() == deepcopy(simple())
    assert Mode.PAPER in Mode
