"""An answer knows when it was known, and nothing after that moment changes it."""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal as D

import numpy as np
import pytest
from backtest_samples import day_bars, noise
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk.core.domain import Bar
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.labels import LabelKind, LabelSpec, answers


def bars(*prices: tuple[float, float, float, float]) -> list[Bar]:
    """Open, high, low, close."""
    made = day_bars([100.0] * len(prices))
    return [
        replace(bar, open=D(str(o)), high=D(str(h)), low=D(str(low)), close=D(str(c)))
        for bar, (o, h, low, c) in zip(made, prices, strict=True)
    ]


def flat(*closes: float) -> list[Bar]:
    return bars(*((close, close, close, close) for close in closes))


def test_up_or_down_by_hand() -> None:
    """The order is filled at the open of the next bar, so the answer starts there and not at this close."""
    line = bars((100, 100, 100, 100), (110, 120, 105, 112), (112, 112, 108, 109), (109, 130, 109, 120))
    found = answers(line, LabelSpec(bars=2))
    assert found.value[:2].tolist() == [0, 1]  # 110 to 109, then 112 to 120
    assert np.isnan(found.value[2:]).all()
    assert found.known_at[:2].tolist() == [line[2].available_at.timestamp(), line[3].available_at.timestamp()]
    assert answers(line, LabelSpec(bars=2, rise=0.08)).value[1] == 0  # 7.1% is not enough
    assert answers(line, LabelSpec(bars=2, rise=0.07)).value[1] == 1


def barrier(line: Sequence[Bar], width: float, count: int = 3) -> tuple[float, float]:
    found = answers(line, LabelSpec(LabelKind.BARRIER, bars=count, width=width))
    return float(found.value[21]), float(found.known_at[21])


def calm() -> list[Bar]:
    """22 days that move by 1% up and down, so the usual move of a day is known."""
    return flat(*(100.0 if number % 2 else 101.0 for number in range(22)))


def after(*prices: tuple[float, float, float, float]) -> list[Bar]:
    line = calm()
    more = bars(*([(1, 1, 1, 1)] * 22), *prices)[22:]
    return [*line, *more]


def test_the_first_barrier_decides() -> None:
    quiet = (100.0, 100.1, 99.9, 100.0)
    up = after((100, 101, 99.5, 100), (100, 110, 100, 109), (109, 109, 50, 50))
    assert barrier(up, 1.0) == (1, up[23].available_at.timestamp())
    down = after((100, 101, 99.5, 100), (100, 100, 90, 91), (91, 150, 91, 150))
    assert barrier(down, 1.0) == (0, down[23].available_at.timestamp())
    both = after((100, 110, 90, 100), quiet, quiet)
    assert barrier(both, 1.0) == (0, both[22].available_at.timestamp())  # nobody knows which came first
    neither = after(quiet, quiet, (100, 100.5, 99.8, 100.4))
    assert barrier(neither, 1.0) == (1, neither[24].available_at.timestamp())
    assert barrier(after(quiet, quiet, (100, 100.5, 99.4, 99.5)), 1.0)[0] == 0


def test_the_barrier_does_not_know_the_next_move() -> None:
    """From the days before it is 1.72% away. With the first day of the answer it would be 1.78%."""
    line = after((100, 101.5, 100, 101.5), (101.5, 101.75, 101, 101.5), (101.5, 101.5, 98.9, 99))
    assert barrier(line, 1.0) == (1, line[23].available_at.timestamp())


def test_a_barrier_needs_days_before_it() -> None:
    found = answers(day_bars(noise(60, 1)), LabelSpec(LabelKind.BARRIER, bars=3))
    assert np.isnan(found.value[:21]).all()
    assert not np.isnan(found.value[21:-3]).any()
    still = answers(flat(*[100.0] * 40), LabelSpec(LabelKind.BARRIER, bars=3))
    assert np.isnan(still.value).all()  # a price that never moves has no usual move


@settings(max_examples=60, deadline=None)
@given(
    st.sampled_from(LabelKind), st.integers(1, 10), st.integers(0, 1000), st.integers(30, 70),
)  # fmt: skip
def test_nothing_after_the_answer_changes_it(kind: LabelKind, count: int, seed: int, cut: int) -> None:
    line = day_bars(noise(90, seed))
    changed = [*line[:cut], *day_bars(noise(90, seed + 1, 0.2))[cut:]]
    spec = LabelSpec(kind, bars=count)
    one, two = answers(line, spec), answers(changed, spec)
    known = one.known_at <= line[cut - 1].available_at.timestamp()
    assert known.sum() >= cut - 21 - count - 1
    assert (one.value[known] == two.value[known]).all()
    begins = np.array([bar.available_at.timestamp() for bar in line])
    asked = ~np.isnan(one.value)
    assert (one.known_at[asked] > begins[asked]).all()
    longest = np.append(begins, [np.inf] * count)[count:][:90]
    assert (one.known_at[asked] <= longest[asked]).all()


def test_wrong_questions_are_refused() -> None:
    for wrong in ({"bars": 0}, {"bars": 253}, {"rise": float("nan")}, {"rise": 1.0}, {"width": 0.0}):
        with pytest.raises(ModelInputError):
            LabelSpec(**wrong)
    assert np.isnan(answers(flat(100, 101), LabelSpec(bars=5)).value).all()
