"""No answer may reach from the days that are learned from into the days of the test."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.validation.errors import ValidationError
from quantdesk.validation.splits import Split, combinatorial, purged, walk_forward


def test_walk_forward_by_hand() -> None:
    assert list(walk_forward(10, 2, first=4, gap=2)) == [
        Split((0, 1, 2, 3), (6, 7)),
        Split((0, 1, 2, 3, 4, 5), (8, 9)),
    ]
    (_, second) = walk_forward(10, 2, first=4, gap=2, whole_past=False)
    assert second == Split((2, 3, 4, 5), (8, 9))


@given(
    st.integers(5, 200), st.integers(1, 8), st.integers(1, 60), st.integers(0, 10), st.booleans()
)  # fmt: skip
def test_the_past_never_touches_the_test(count: int, parts: int, first: int, gap: int, whole: bool) -> None:
    if count - first - gap < parts:
        with pytest.raises(ValidationError):
            list(walk_forward(count, parts, first=first, gap=gap, whole_past=whole))
        return
    found = list(walk_forward(count, parts, first=first, gap=gap, whole_past=whole))
    assert [place for split in found for place in split.test] == list(range(first + gap, count))
    for split in found:
        assert len(split.train) >= first
        assert split.test[0] - split.train[-1] == gap + 1
        assert whole or len(split.train) == first


@pytest.mark.parametrize("wrong", [{"parts": 0}, {"first": 0}, {"gap": -1}])
def test_wrong_wishes_are_refused(wrong: dict[str, int]) -> None:
    given: dict[str, int] = {"parts": 2, "first": 3, "gap": 0} | wrong
    with pytest.raises(ValidationError):
        list(walk_forward(20, given["parts"], first=given["first"], gap=given["gap"]))


def test_purged_by_hand() -> None:
    """Each answer takes two more days. The test on days 3 to 5 is known on day 7."""
    begins = [float(day) for day in range(9)]
    ends = [day + 2 for day in begins]
    parts = list(purged(begins, ends, 3))
    assert parts[1] == Split((0, 8), (3, 4, 5))
    assert parts[0] == Split((5, 6, 7, 8), (0, 1, 2))
    assert next(purged(begins, ends, 3, embargo=1)) == Split((6, 7, 8), (0, 1, 2))


def test_every_choice_of_parts_is_the_test_once() -> None:
    begins = [float(day) for day in range(8)]
    ends = [day + 1 for day in begins]
    found = list(combinatorial(begins, ends, 4, 2))
    assert [split.test for split in found][:3] == [(0, 1, 2, 3), (0, 1, 4, 5), (0, 1, 6, 7)]
    assert len(found) == 6
    assert found[1].train == (7,)  # 2 and 3 touch a test on one of their sides, and so does 6
    assert found[2].train == (3, 4)
    for tested in (0, 4):
        with pytest.raises(ValidationError):
            list(combinatorial(begins, ends, 4, tested))


@given(
    st.lists(st.tuples(st.floats(0, 5), st.floats(0, 20)), min_size=4, max_size=60),
    st.integers(2, 4),
    st.floats(0, 5),
)
def test_no_answer_overlaps_the_test(steps: list[tuple[float, float]], parts: int, embargo: float) -> None:
    begins, ends, now = [], [], 0.0
    for wait, long in steps:
        now += wait
        begins.append(now)
        ends.append(now + long)
    tested: list[int] = []
    for split in purged(begins, ends, parts, embargo=embargo):
        first, last = begins[split.test[0]], max(ends[place] for place in split.test)
        tested += split.test
        for place in split.train:
            assert ends[place] < first or begins[place] > last + embargo
    assert tested == list(range(len(steps)))


def test_samples_must_make_sense() -> None:
    for begins, ends, parts in (
        ([1.0, 2.0], [2.0, 3.0], 1),
        ([1.0, 2.0], [2.0, 3.0], 3),
        ([1.0, 2.0], [2.0], 2),
        ([2.0, 1.0], [3.0, 3.0], 2),
        ([1.0, 2.0], [0.0, 3.0], 2),
    ):
        with pytest.raises(ValidationError):
            list(purged(begins, ends, parts))
    with pytest.raises(ValidationError):
        list(purged([1.0, 2.0], [2.0, 3.0], 2, embargo=-1))
