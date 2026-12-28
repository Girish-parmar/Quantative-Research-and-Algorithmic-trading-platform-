"""The saved strategy format. Reading and writing it again gives the same text."""

import json
from decimal import Decimal
from math import isfinite
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)

from quantdesk.core.domain import Side, Timeframe
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.models import Definition, ParameterType, ParameterValue, Space
from quantdesk.scanner.conditions import parse, to_json
from quantdesk.scanner.errors import ConditionError
from quantdesk.strategies.errors import StrategyError

LARGEST_TEXT = 200_000


def _exact(value: object) -> object:
    """A number in the file is read as it is written: 0.1 is exactly one tenth."""
    if isinstance(value, bool):
        raise ValueError("a number is needed")  # noqa: TRY004 - pydantic turns only this into a message
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("a number must have an end")
    return Decimal(str(value)) if isinstance(value, float) else value


def _plain(value: Any) -> Any:
    if not isinstance(value, Decimal):
        return value
    return int(value) if value == value.to_integral_value() else float(value)


Number = Annotated[Decimal, BeforeValidator(_exact), PlainSerializer(_plain)]
Fraction = Annotated[Number, Field(gt=0, le=1)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Symbol = Annotated[str, StringConstraints(pattern=r"^/?[A-Z][A-Z0-9.]{0,14}$")]


def _condition(data: object) -> object:
    try:
        return to_json(parse(data))
    except ConditionError as error:
        raise ValueError(error.message) from None


Condition = Annotated[dict[str, Any], BeforeValidator(_condition)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Parameter(_Part):
    type: ParameterType
    default: StrictBool | Number | str
    min: Number | None = None
    max: Number | None = None
    step: Number | None = None
    choices: tuple[str, ...] | None = None

    def definition(self, name: str) -> Definition:
        whole = self.type is ParameterType.INT

        def number(value: Any) -> Any:
            return int(value) if whole and isinstance(value, Decimal) and value % 1 == 0 else value

        low, high, step = number(self.min), number(self.max), number(self.step)
        return Definition(name, self.type, number(self.default), low, high, step, self.choices or ())


class SharesLeg(_Part):
    kind: Literal["share", "future"]
    side: Side


class Days(_Part):
    min: int = Field(ge=0, le=1_000)
    max: int = Field(ge=0, le=1_000)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.min > self.max:
            raise ValueError("the smallest number of days is above the largest")
        return self


class OptionLeg(_Part):
    """The contract is chosen by rule when the order is made: the nearest delta, then the nearest expiry."""

    kind: Literal["option"]
    side: Side
    right: Literal["call", "put"]
    days_to_expiry: Days
    delta: Annotated[Number, Field(gt=0, lt=1)]
    """Without its sign, for calls and puts."""
    ratio: int = Field(default=1, ge=1, le=10)


Leg = Annotated[SharesLeg | OptionLeg, Field(discriminator="kind")]


class Reduce(_Part):
    type: Literal["reduce"]
    fraction: Annotated[Number, Field(gt=0, lt=1)]


class Add(_Part):
    type: Literal["add"]
    fraction: Fraction


class Roll(_Part):
    """Close the options and open new ones by the same rules."""

    type: Literal["roll"]


class Adjustment(_Part):
    """`once` acts one time for each position. `continuous` may act again, within its own limits."""

    id: Key
    mode: Literal["once", "continuous"]
    when: Condition
    action: Annotated[Reduce | Add | Roll, Field(discriminator="type")]
    max_times: int | None = Field(default=None, ge=1, le=20)
    minutes_between: int | None = Field(default=None, ge=1, le=100_000)

    @model_validator(mode="after")
    def _has_limits(self) -> Self:
        given = (self.max_times is not None, self.minutes_between is not None)
        if given != (self.mode == "continuous",) * 2:
            raise ValueError(
                "a continuous adjustment needs max_times and minutes_between; one that acts once has none"
            )
        return self


class RuleSet(_Part):
    id: Key
    entry: Condition
    legs: tuple[Leg, ...] = Field(min_length=1, max_length=4)
    sizing: dict[str, Annotated[Any, BeforeValidator(_exact), PlainSerializer(_plain)]]
    stop_loss_pct: Annotated[Number, Field(gt=0, lt=1)] | None = None
    """Closes the position after this loss. Sizing and risk count with it."""
    adjustments: tuple[Adjustment, ...] = Field(default=(), max_length=20)
    exit: Condition

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        options = [leg for leg in self.legs if isinstance(leg, OptionLeg)]
        if len(options) not in (0, len(self.legs)) or (not options and len(self.legs) > 1):
            raise ValueError("a set has one leg of shares or futures, or only options")
        if any(isinstance(item.action, Roll) for item in self.adjustments) and not options:
            raise ValueError("only options can be rolled")
        if self.sizing.get("method") == "risk_per_trade" and self.stop_loss_pct is None:
            raise ValueError("sizing by risk needs stop_loss_pct")
        _unique("adjustment", [item.id for item in self.adjustments])
        return self


class Data(_Part):
    source: Annotated[str, StringConstraints(min_length=1, max_length=50)] = "alpaca"
    prices: Literal["raw", "split", "all"] = "raw"


class EventRule(_Part):
    """What to do in the days before an event. A date that is not known blocks entries."""

    type: Literal["earnings", "ex_dividend", "split", "central_bank", "inflation", "jobs"]
    action: Literal["block_entries", "exit_before"]
    days: int = Field(ge=0, le=30)


class Execution(_Part):
    """How a position is entered. Exits always use one order at the price that is shown."""

    method: Literal["limit", "limit_chase", "twap", "vwap", "tranches"] = "limit"
    max_revisions: int = Field(default=0, ge=0, le=20)
    seconds_between: int = Field(default=5, ge=1, le=600)
    final_action: Literal["cancel"] = "cancel"
    slices: int | None = Field(default=None, ge=2, le=50)
    """The number of parts for twap, vwap and tranches."""
    duration_minutes: int | None = Field(default=None, ge=1, le=390)
    """For twap and vwap. What is not filled by then is cancelled."""
    price_limit_pct: Annotated[Number, Field(gt=0, le=Decimal("0.05"))] | None = None
    """How much worse than at the start the price may get. Without it: 1%."""

    @model_validator(mode="after")
    def _fits_the_method(self) -> Self:
        needs_time = self.method in {"twap", "vwap"}
        if (self.slices is not None) != (needs_time or self.method == "tranches"):
            raise ValueError("slices belongs to twap, vwap and tranches, and they need it")
        if (self.duration_minutes is not None) != needs_time:
            raise ValueError("duration_minutes belongs to twap and vwap, and they need it")
        if self.method == "limit" and self.price_limit_pct is not None:
            raise ValueError("price_limit_pct belongs to the methods with several orders")
        return self


class Limits(_Part):
    max_entries_per_day: int = Field(default=1, ge=1, le=100)
    on_order_error: Literal["exit_and_pause", "pause"] = "pause"


class Document(_Part):
    schema_version: Literal[1]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    universe: tuple[Symbol, ...] = Field(min_length=1, max_length=500)
    timeframe: Timeframe
    data: Data = Data()
    parameters: dict[Key, Parameter] = Field(default={}, max_length=50)
    sets: tuple[RuleSet, ...] = Field(min_length=1, max_length=10)
    universal_exit: Condition | None = None
    events: tuple[EventRule, ...] = Field(default=(), max_length=20)
    execution: Execution = Execution()
    limits: Limits = Limits()

    @model_validator(mode="after")
    def _names_are_unique(self) -> Self:
        _unique("set", [item.id for item in self.sets])
        _unique("symbol", list(self.universe))
        if self.execution.method == "vwap" and any(
            isinstance(leg, OptionLeg) for item in self.sets for leg in item.legs
        ):
            raise ValueError("vwap needs a usual volume, which options do not have")
        try:
            self.space.check({})
        except ParameterError as error:
            raise ValueError(f"parameters: {error.message}") from None
        return self

    @property
    def space(self) -> Space:
        return Space(tuple(item.definition(name) for name, item in self.parameters.items()))

    def to_text(self) -> str:
        return json.dumps(self.model_dump(mode="json", exclude_none=True), sort_keys=True)


type Values = dict[str, ParameterValue]


def _unique(what: str, names: list[str]) -> None:
    for name in names:
        if names.count(name) > 1:
            raise ValueError(f"the {what} {name} is there twice")


def read(data: object) -> Document:
    """Every mistake is named with its place in the document."""
    try:
        found = Document.model_validate(data)
    except ValidationError as error:
        problems = [
            f"{'.'.join(map(str, item['loc'])) or 'strategy'}: {item['msg'].removeprefix('Value error, ')}"
            for item in error.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise StrategyError("; ".join(problems[:10])) from None
    if len(found.to_text()) > LARGEST_TEXT:
        raise StrategyError("The strategy is too long.")
    return found
