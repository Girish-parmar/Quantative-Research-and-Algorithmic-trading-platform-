"""Parameter definitions and the values they allow."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from quantdesk.core.money import InvalidAmountError, to_decimal
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.expressions import RESERVED

type ParameterValue = int | Decimal | str | bool

_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")


class ParameterType(StrEnum):
    INT = "int"
    DECIMAL = "decimal"
    CHOICE = "choice"
    SWITCH = "switch"


_NUMBERS = {ParameterType.INT, ParameterType.DECIMAL}


@dataclass(frozen=True, slots=True)
class Definition:
    name: str
    type: ParameterType
    default: ParameterValue
    min: int | Decimal | None = None
    max: int | Decimal | None = None
    step: int | Decimal | None = None
    choices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name) or self.name in RESERVED:
            raise ParameterError(f"'{self.name}' cannot be a parameter name.")
        if self.type in _NUMBERS:
            self._check_range()
        elif (self.min, self.max, self.step) != (None, None, None):
            raise self._refuse("only a number has a range")
        if bool(self.choices) != (self.type is ParameterType.CHOICE):
            raise self._refuse("a choice needs a list of choices, and nothing else has one")
        object.__setattr__(self, "default", self.check(self.default))

    def _check_range(self) -> None:
        limits = [self._number(value) for value in (self.min, self.max, self.step)]
        low, high, step = limits
        if low > high or step <= 0:
            raise self._refuse("the range is empty or the step is not above zero")
        for name, value in zip(("min", "max", "step"), limits, strict=True):
            object.__setattr__(self, name, value)

    def _refuse(self, problem: str) -> ParameterError:
        return ParameterError(f"{self.name}: {problem}.")

    def _number(self, value: object) -> int | Decimal:
        """Whole numbers stay whole. A float is refused, because it is not exact."""
        if self.type is ParameterType.INT:
            if type(value) is int:
                return value
            raise self._refuse("a whole number is needed")
        try:
            return to_decimal(value)
        except InvalidAmountError:
            raise self._refuse("an exact number is needed, written as text such as 0.10") from None

    def check(self, value: object) -> ParameterValue:
        if self.type in _NUMBERS:
            return self._in_range(self._number(value))
        if self.type is ParameterType.SWITCH and isinstance(value, bool):
            return value
        if self.type is ParameterType.CHOICE and isinstance(value, str) and value in self.choices:
            return value
        raise self._refuse(f"choose one of {', '.join(self.choices) or 'on, off'}")

    def _in_range(self, value: int | Decimal) -> int | Decimal:
        low, high, step = Decimal(self.min or 0), Decimal(self.max or 0), Decimal(self.step or 1)
        if not low <= value <= high or (value - low) % step != 0:
            raise self._refuse(f"use a value from {low} to {high} in steps of {step}")
        return value


@dataclass(frozen=True, slots=True)
class Space:
    """All parameters of one strategy."""

    definitions: tuple[Definition, ...]

    def __post_init__(self) -> None:
        names = [item.name for item in self.definitions]
        for name in names:
            if names.count(name) > 1:
                raise ParameterError(f"{name}: the name is used twice.")

    def check(self, values: Mapping[str, object]) -> dict[str, ParameterValue]:
        """Return a complete set. Missing values take their default; unknown names are refused."""
        unknown = sorted(set(values) - {item.name for item in self.definitions})
        if unknown:
            raise ParameterError(f"Unknown parameter: {', '.join(unknown)}.")
        return {item.name: item.check(values.get(item.name, item.default)) for item in self.definitions}

    def to_json(self) -> str:
        fields = ("name", "type", "default", "min", "max", "step", "choices")
        return json.dumps([{f: _plain(getattr(item, f)) for f in fields} for item in self.definitions])

    @classmethod
    def from_json(cls, text: str) -> "Space":
        return cls(tuple(_definition(item) for item in json.loads(text)))

    def values_to_json(self, values: Mapping[str, object]) -> str:
        checked = self.check(values)
        return json.dumps({name: _plain(value) for name, value in checked.items()}, sort_keys=True)

    def values_from_json(self, text: str) -> dict[str, ParameterValue]:
        return self.check(json.loads(text))


def _plain(value: Any) -> Any:
    """Decimals become normalised text, so 0.1 and 0.10 are saved the same way."""
    return format(value.normalize(), "f") if isinstance(value, Decimal) else value


def _definition(item: Mapping[str, Any]) -> Definition:
    return Definition(**{**item, "type": ParameterType(item["type"]), "choices": tuple(item["choices"])})


@dataclass(frozen=True, slots=True)
class ParameterSet:
    """One saved version. It never changes; a new value makes a new version."""

    id: UUID
    strategy_version_id: UUID
    name: str
    version: int
    space: Space
    values: dict[str, ParameterValue]
    created_by: UUID
    created_at: datetime
