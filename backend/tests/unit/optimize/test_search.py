"""Which settings are tried next. Every setting that is tried is inside the range of its parameters."""

from decimal import Decimal as D

import pytest

from quantdesk.optimize.errors import OptimizeError
from quantdesk.optimize.search import MOST_TRIALS, Method, choices, count_all, proposals
from quantdesk.parameters.models import Definition, ParameterType, ParameterValue, Space

SPACE = Space(
    (
        Definition("days", ParameterType.INT, 5, 3, 20, 1),
        Definition("part", ParameterType.DECIMAL, D("0.2"), D("0.1"), D("0.5"), D("0.1")),
        Definition("side", ParameterType.CHOICE, "up", choices=("up", "down")),
        Definition("late", ParameterType.SWITCH, default=False),
    )
)
type Values = dict[str, ParameterValue]


def all_of(
    method: Method, count: int, names: tuple[str, ...], seed: int = 1, goal: Values | None = None
) -> list[Values]:
    """Ask until there is nothing left. The score is best at `goal`."""
    search = proposals(method, SPACE, SPACE.check({}), names, count, seed)
    found: list[Values] = []
    scores: list[float | None] = []
    while (values := search(found, scores)) is not None:
        found.append(values)
        scores.append(None if goal is None else -abs(float(values["days"]) - float(goal["days"])))
    return found


def test_every_value_of_a_parameter() -> None:
    days, part, side, late = SPACE.definitions
    assert choices(days) == tuple(range(3, 21))
    assert choices(part) == (D("0.1"), D("0.2"), D("0.3"), D("0.4"), D("0.5"))
    assert (choices(side), choices(late)) == (("up", "down"), (False, True))
    assert count_all(SPACE, ("days", "part", "late")) == 18 * 5 * 2


def test_a_range_that_does_not_end_on_a_step() -> None:
    odd = Definition("x", ParameterType.INT, 1, 1, 6, 2)
    assert choices(odd) == (1, 3, 5)


def test_the_grid_tries_everything_once() -> None:
    found = all_of(Method.GRID, 500, ("days", "side"))
    assert len(found) == 36
    assert len({(item["days"], item["side"]) for item in found}) == 36
    assert {(item["part"], item["late"]) for item in found} == {(D("0.2"), False)}


def test_a_grid_that_is_too_large_is_refused_and_not_cut() -> None:
    with pytest.raises(OptimizeError, match="180"):
        all_of(Method.GRID, 179, ("days", "part", "late"))


@pytest.mark.parametrize("method", [Method.RANDOM, Method.BAYES])
def test_other_searches_never_repeat_themselves(method: Method) -> None:
    found = all_of(method, 25, ("days", "part"), goal={"days": 9})
    assert len(found) == 25
    assert len({SPACE.values_to_json(item) for item in found}) == 25
    for item in found:
        SPACE.check(item)
    assert found == all_of(method, 25, ("days", "part"), goal={"days": 9})
    assert found != all_of(method, 25, ("days", "part"), seed=2, goal={"days": 9})


@pytest.mark.parametrize("method", [Method.RANDOM, Method.BAYES])
def test_a_small_space_ends_early(method: Method) -> None:
    assert len(all_of(method, 25, ("side", "late"), goal={"days": 9})) == 4


def test_the_clever_search_goes_where_it_was_good() -> None:
    """After some first tries it looks near the best place more often than chance does."""

    def near(method: Method) -> int:
        total = 0
        for seed in range(5):
            tried = all_of(method, 30, ("days", "part", "side", "late"), seed=seed, goal={"days": 9})
            total += sum(abs(float(item["days"]) - 9) <= 1 for item in tried)
        return total

    assert near(Method.BAYES) > 1.5 * near(Method.RANDOM)


def test_failures_do_not_break_the_clever_search() -> None:
    search = proposals(Method.BAYES, SPACE, SPACE.check({}), ("days", "part"), 30, 1)
    found: list[Values] = []
    scores: list[float | None] = []
    while (values := search(found, scores)) is not None:
        found.append(values)
        scores.append(None if len(found) % 2 else 0.5)
    assert len(found) == 30


def test_the_clever_search_leaves_a_place_where_everything_fails() -> None:
    """All scores are below zero, so a failure that counted as zero would look like the best one."""
    search = proposals(Method.BAYES, SPACE, SPACE.check({}), ("days", "part"), 40, 3)
    found: list[Values] = []
    scores: list[float | None] = []
    while (values := search(found, scores)) is not None:
        found.append(values)
        days = float(values["days"])
        scores.append(None if days > 11 else -1 - abs(days - 5))
    later = scores[10:]
    assert later.count(None) < len(later) / 3  # by chance it would be half


@pytest.mark.parametrize(
    ("names", "count", "text"),
    [
        ((), 5, "at least one"),
        (("days", "days"), 5, "twice"),
        (("other",), 5, "other"),
        (("days",), 1, "between"),
        (("days",), MOST_TRIALS + 1, "between"),
    ],
)
def test_wrong_wishes_are_refused(names: tuple[str, ...], count: int, text: str) -> None:
    with pytest.raises(OptimizeError, match=text):
        proposals(Method.RANDOM, SPACE, SPACE.check({}), names, count, 1)


def test_a_parameter_with_one_value_cannot_be_searched() -> None:
    space = Space((Definition("x", ParameterType.INT, 1, 1, 1, 1),))
    with pytest.raises(OptimizeError, match="only one value"):
        proposals(Method.GRID, space, space.check({}), ("x",), 5, 1)
