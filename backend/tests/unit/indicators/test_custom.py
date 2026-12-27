import pytest

from quantdesk.indicators.custom import MAX_TEXT, check_draft, sample_bars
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
