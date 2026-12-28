"""Divides time into a part to learn from and a part to test on. No answer reaches from one into the other."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations, pairwise

from quantdesk.validation.errors import ValidationError


@dataclass(frozen=True, slots=True)
class Split:
    """Places of the samples, in their order."""

    train: tuple[int, ...]
    test: tuple[int, ...]


def walk_forward(
    count: int, parts: int, *, first: int, gap: int = 0, whole_past: bool = True
) -> Iterator[Split]:
    """Learn from the past, test on the days that follow, and then move on.

    `first` samples are only learned from. `gap` samples between both parts belong to none of them. Without
    `whole_past`, each part learns from the last `first` samples only.
    """
    if parts < 1 or first < 1 or gap < 0 or count - first - gap < parts:
        raise ValidationError("There are too few days for these parts.")
    begin = first + gap
    edges = [begin + (count - begin) * number // parts for number in range(parts + 1)]
    for left, right in pairwise(edges):
        end = left - gap
        yield Split(tuple(range(0 if whole_past else end - first, end)), tuple(range(left, right)))


def purged(
    begins: Sequence[float], ends: Sequence[float], parts: int, *, embargo: float = 0.0
) -> Iterator[Split]:
    """Each part is the test once. A sample is not learned from if its answer touches the time of the test.

    An answer runs from `begins` to `ends`, for example from a signal until its trade is closed. After the
    test, samples that begin within `embargo` are left out too, because what they see still contains the test.
    """
    yield from combinatorial(begins, ends, parts, 1, embargo=embargo)


def combinatorial(
    begins: Sequence[float], ends: Sequence[float], parts: int, tested: int, *, embargo: float = 0.0
) -> Iterator[Split]:
    """The same, but every choice of `tested` parts is the test once. So there are more tests to compare."""
    count = len(begins)
    if parts < 2 or count < parts or len(ends) != count or embargo < 0 or not 1 <= tested < parts:
        raise ValidationError("There are too few samples for these parts.")
    if any(end < begin for begin, end in zip(begins, ends, strict=True)) or list(begins) != sorted(begins):
        raise ValidationError("The samples are not in time order, or an answer ends before it begins.")
    edges = [count * number // parts for number in range(parts + 1)]
    for chosen in combinations(pairwise(edges), tested):
        places = [place for left, right in chosen for place in range(left, right)]
        times = [(begins[left], max(ends[left:right]) + embargo) for left, right in chosen]
        train = [
            place
            for place in sorted(set(range(count)) - set(places))
            if all(ends[place] < first or begins[place] > last for first, last in times)
        ]
        yield Split(tuple(train), tuple(places))
