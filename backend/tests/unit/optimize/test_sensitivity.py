"""Whether the results around a setting are as good as the setting itself."""

from decimal import Decimal as D

import pytest

from quantdesk.optimize.errors import OptimizeError
from quantdesk.optimize.sensitivity import Tried, heatmap, influence, steadiness
from quantdesk.parameters.models import Definition, ParameterType, Space

SPACE = Space(
    (
        Definition("days", ParameterType.INT, 2, 1, 4, 1),
        Definition("part", ParameterType.DECIMAL, D("0.1"), D("0.1"), D("0.3"), D("0.1")),
        Definition("side", ParameterType.CHOICE, "up", choices=("up", "down")),
    )
)


def tried(days: int, part: str, score: float | None, side: str = "up") -> Tried:
    return Tried({"days": days, "part": D(part), "side": side}, score)


FULL = [tried(days, part, days - 10 * float(part)) for days in (1, 2, 3, 4) for part in ("0.1", "0.2", "0.3")]


def test_steadiness_by_hand() -> None:
    """Around 2 and 0.2 are 1/0.2, 3/0.2, 2/0.1 and 2/0.3. Their scores are -1, 1, 1 and -1."""
    found = steadiness(SPACE, FULL, FULL[4])
    assert (found.neighbours, found.better_than_zero) == (4, 0.5)
    assert found.lowest == pytest.approx(-1)


def test_a_corner_has_fewer_neighbours_and_failures_are_bad_ones() -> None:
    results = [
        tried(1, "0.1", 1.0),
        tried(2, "0.1", None),
        tried(1, "0.2", 2.0),
        tried(1, "0.1", 9.0, "down"),
    ]
    found = steadiness(SPACE, results, results[0])
    assert (found.neighbours, found.better_than_zero, found.lowest) == (2, 0.5, None)
    alone = steadiness(SPACE, results[:1], results[0])
    assert (alone.neighbours, alone.better_than_zero) == (0, None)


def test_a_map_of_two_parameters() -> None:
    found = heatmap(SPACE, FULL[:-1], "days", "part")
    assert (found.across, found.down) == ((1, 2, 3, 4), (D("0.1"), D("0.2"), D("0.3")))
    assert found.cells[0] == pytest.approx((0, 1, 2, 3))
    assert found.cells[2][:3] == pytest.approx((-2, -1, 0))
    assert found.cells[2][3] is None  # it was not tried, which is not the same as zero


def test_other_parameters_are_put_together_by_their_middle() -> None:
    results = [tried(1, "0.1", 1.0), tried(1, "0.1", 5.0, "down"), tried(1, "0.2", None)]
    found = heatmap(SPACE, results, "days", "part")
    assert found.cells == ((3.0,), (None,))
    for wrong in (("days", "days"), ("days", "other")):
        with pytest.raises(OptimizeError):
            heatmap(SPACE, results, *wrong)


def test_how_much_each_parameter_matters() -> None:
    found = influence(FULL, ("days", "part", "side"))
    days, part, side = found
    assert (days.name, days.values) == ("days", (1, 2, 3, 4))
    assert days.middles == pytest.approx((-1, 0, 1, 2))
    assert days.spread == pytest.approx(3)
    assert part.spread == pytest.approx(2)
    assert side.spread == 0
    (nothing,) = influence([tried(1, "0.1", None)], ("days",))
    assert (nothing.middles, nothing.spread) == ((None,), 0)
