from decimal import Decimal as D
from typing import Any

import pytest

from quantdesk.core.errors import ErrorCode
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.models import Definition, ParameterType, Space

INT, DECIMAL, CHOICE, SWITCH = (
    ParameterType.INT,
    ParameterType.DECIMAL,
    ParameterType.CHOICE,
    ParameterType.SWITCH,
)
FAST = Definition("fast", INT, 20, min=5, max=50, step=5)
TARGET = Definition("target", DECIMAL, D("0.10"), min=D("0.05"), max=D("0.30"), step=D("0.05"))
SIDE = Definition("side", CHOICE, "both", choices=("long", "short", "both"))
HEDGE = Definition("hedge", SWITCH, False)
SPACE = Space((FAST, TARGET, SIDE, HEDGE))


def test_missing_values_take_their_default() -> None:
    assert SPACE.check({"fast": 25}) == {"fast": 25, "target": D("0.10"), "side": "both", "hedge": False}


@pytest.mark.parametrize(
    "values",
    [
        {"fast": 4},
        {"fast": 51},
        {"fast": 22},
        {"fast": "20"},
        {"fast": 20.0},
        {"fast": True},
        {"fast": None},
        {"fast": D(20)},
        {"target": "0.31"},
        {"target": "0.04"},
        {"target": "0.07"},
        {"target": 0.1},
        {"target": "NaN"},
        {"target": "x"},
        {"target": True},
        {"side": "up"},
        {"side": 1},
        {"hedge": 1},
        {"hedge": "yes"},
    ],
)
def test_out_of_range_values_are_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ParameterError, match=next(iter(values))) as caught:
        SPACE.check(values)
    assert caught.value.code == ErrorCode.PARAM_OUT_OF_RANGE


def test_an_unknown_parameter_is_refused() -> None:
    with pytest.raises(ParameterError, match="slow"):
        SPACE.check({"slow": 1})


@pytest.mark.parametrize(
    ("value", "exact"), [("0.05", D("0.05")), ("0.30", D("0.30")), (D("0.15"), D("0.15"))]
)
def test_edges_and_exact_decimals_are_allowed(value: object, exact: D) -> None:
    assert SPACE.check({"target": value})["target"] == exact


@pytest.mark.parametrize(
    "bad",
    [
        {"default": 51},
        {"min": 60},
        {"step": 0},
        {"min": None},
        {"name": "Fast"},
        {"name": "a b"},
        {"name": "and"},
        {"choices": ("a",)},
    ],
)
def test_a_contradicting_definition_is_refused(bad: dict[str, Any]) -> None:
    values: dict[str, Any] = {"name": "fast", "type": INT, "default": 20, "min": 5, "max": 50, "step": 5}
    with pytest.raises(ParameterError):
        Definition(**(values | bad))


def test_names_are_unique() -> None:
    with pytest.raises(ParameterError, match="fast"):
        Space((FAST, FAST))


def test_a_space_survives_json_exactly() -> None:
    assert Space.from_json(SPACE.to_json()) == SPACE
    values = SPACE.check({"target": "0.15"})
    assert SPACE.values_from_json(SPACE.values_to_json(values)) == values
