from dataclasses import replace

import numpy as np
import pytest

from quantdesk.indicators.custom import MAX_TEXT, check_draft, sample_bars, settings_to_try
from quantdesk.indicators.errors import IndicatorError
from quantdesk.indicators.models import CustomKind, Draft
from quantdesk.parameters.models import Definition, ParameterType, Space


def draft(**changes: object) -> Draft:
    values: dict[str, object] = {
        "name": "my_line",
        "kind": CustomKind.FORMULA,
        "text": "close / open",
        "space": Space(()),
        "outputs": ("value",),
        "warmup_bars": 1,
    }
    return Draft(**(values | changes))  # type: ignore[arg-type]


def test_a_good_draft_passes() -> None:
    check_draft(draft(), {"sma"})
    check_draft(draft(kind=CustomKind.PYTHON, outputs=("up", "down")), {"sma"})


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "sma"},
        {"name": "../x"},
        {"name": "My line"},
        {"text": " "},
        {"kind": CustomKind.PYTHON, "text": "x" * (MAX_TEXT + 1)},
        {"kind": CustomKind.PYTHON, "outputs": ()},
        {"kind": CustomKind.PYTHON, "outputs": ("a", "a")},
        {"kind": CustomKind.PYTHON, "outputs": ("a b",)},
        {"outputs": ("other",)},
        {"warmup_bars": 0},
        {"warmup_bars": 1001},
        {"text": "close + unknown"},
        {"text": "close +"},
        {"space": Space((Definition("way", ParameterType.CHOICE, "a", choices=("a", "b")),))},
        {"space": Space((Definition("close", ParameterType.INT, 1, 1, 2, 1),))},
    ],
)
def test_a_wrong_draft_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(IndicatorError):
        check_draft(draft(**changes), {"sma"})


def test_sample_bars_are_the_same_each_time_and_have_several_bars_a_day() -> None:
    one, two = sample_bars(50), sample_bars(50)
    assert one.close.tolist() == two.close.tolist()
    assert (one.high >= one.close).all()
    assert (one.low <= one.open).all()
    assert len(set((one.time // 86_400).tolist())) < 50


def test_new_code_is_tried_with_every_choice_and_both_ends_of_a_range() -> None:
    """An end that lies between two steps can never be chosen, so it is not tried."""
    space = Space(
        (
            Definition("bars", ParameterType.INT, 5, 2, 10, 3),
            Definition("line", ParameterType.CHOICE, "fast", choices=("fast", "slow")),
            Definition("smooth", ParameterType.SWITCH, True),
        )
    )
    usual = {"bars": 5, "line": "fast", "smooth": True}
    assert settings_to_try(space) == [
        usual, usual | {"bars": 2}, usual | {"line": "slow"}, usual | {"smooth": False}
    ]  # fmt: skip


def test_bars_that_do_not_fit_together_are_refused() -> None:
    bars = sample_bars(5)
    with pytest.raises(IndicatorError, match="different lengths"):
        replace(bars, close=bars.close[1:])
    with pytest.raises(IndicatorError, match="not in time order"):
        replace(bars, time=np.flip(bars.time))
