"""Each pass mark alone decides about a result that is good in every other way."""

from dataclasses import replace

import pytest
from validation_samples import MARKS

from quantdesk.validation.gates import Evidence, judge, judge_final

GOOD = Evidence(
    closed_trades=30, t_statistic=2.0, deflated=0.95, overfitting=0.2, return_at_higher_costs=0.0001,
    profitable_neighbours=0.6, drawdown=0.25, sharpe=0.51, benchmark_sharpe=0.5,
)  # fmt: skip


def test_a_result_exactly_at_the_marks_passes() -> None:
    assert [gate.name for gate in judge(GOOD, MARKS) if not gate.passed] == []
    assert len(judge(GOOD, MARKS)) == 8


@pytest.mark.parametrize(
    ("change", "gate"),
    [
        ({"closed_trades": 29}, "closed_trades"),
        ({"t_statistic": 1.99}, "t_statistic"),
        ({"t_statistic": None}, "t_statistic"),
        ({"deflated": 0.949}, "deflated_sharpe"),
        ({"deflated": None}, "deflated_sharpe"),
        ({"overfitting": 0.201}, "overfitting"),
        ({"overfitting": None}, "overfitting"),
        ({"return_at_higher_costs": 0.0}, "higher_costs"),
        ({"return_at_higher_costs": None}, "higher_costs"),
        ({"profitable_neighbours": 0.59}, "neighbours"),
        ({"profitable_neighbours": None}, "neighbours"),
        ({"drawdown": 0.251}, "drawdown"),
        ({"drawdown": None}, "drawdown"),
        ({"sharpe": 0.5}, "benchmark"),
        ({"sharpe": None}, "benchmark"),
        ({"benchmark_sharpe": None}, "benchmark"),
    ],
)
def test_each_mark_counts_alone(change: dict[str, float | None], gate: str) -> None:
    found = judge(replace(GOOD, **change), MARKS)  # type: ignore[arg-type]
    assert [item.name for item in found if not item.passed] == [gate]


def test_the_owner_can_leave_out_the_benchmark() -> None:
    marks = MARKS.model_copy(update={"must_beat_benchmark_sharpe": False})
    assert all(gate.passed for gate in judge(replace(GOOD, sharpe=None), marks))


@pytest.mark.parametrize(
    ("total", "fall", "trades", "failed"),
    [
        (0.01, 0.25, 1, []),
        (0.0, 0.1, 1, ["final_return"]),
        (None, 0.1, 1, ["final_return"]),
        (0.01, 0.26, 1, ["final_drawdown"]),
        (0.01, None, 1, ["final_drawdown"]),
        (0.01, 0.1, 0, ["final_trades"]),
    ],
)
def test_the_final_test(total: float | None, fall: float | None, trades: int, failed: list[str]) -> None:
    found = judge_final(total, fall, trades, MARKS)
    assert [gate.name for gate in found if not gate.passed] == failed
