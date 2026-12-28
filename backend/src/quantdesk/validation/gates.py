"""Compares a result with the pass marks of the owner. What is not known does not pass."""

from dataclasses import dataclass

from quantdesk.core.config import ValidationMarks as Marks


@dataclass(frozen=True, slots=True)
class Evidence:
    """None is not known."""

    closed_trades: int
    t_statistic: float | None
    deflated: float | None
    overfitting: float | None
    return_at_higher_costs: float | None
    profitable_neighbours: float | None
    drawdown: float | None
    sharpe: float | None
    benchmark_sharpe: float | None


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    text: str
    value: float | None
    mark: float | None
    passed: bool


def judge(found: Evidence, marks: Marks) -> tuple[Gate, ...]:
    """Every gate is always shown, also when an early one fails."""

    def at_least(name: str, text: str, value: float | None, mark: float) -> Gate:
        return Gate(name, text, value, mark, value is not None and value >= mark)

    def at_most(name: str, text: str, value: float | None, mark: float) -> Gate:
        return Gate(name, text, value, mark, value is not None and value <= mark)

    def above(name: str, text: str, value: float | None, mark: float | None) -> Gate:
        passed = value is not None and mark is not None and value > mark
        return Gate(name, text, value, mark, passed)

    gates = [
        at_least("closed_trades", "Closed trades", found.closed_trades, marks.min_closed_trades),
        at_least("t_statistic", "Average trade against its spread", found.t_statistic,
            float(marks.min_t_statistic),
        ),
        at_least(
            "deflated_sharpe", "Sureness that it is better than the luckiest trial", found.deflated,
            float(marks.min_deflated_sharpe_probability),
        ),
        at_most(
            "overfitting", "Chance that the best setting was only luck", found.overfitting,
            float(marks.max_overfitting_probability),
        ),
        above("higher_costs", f"Return at {marks.profitable_at_cost_multiple:f} times the costs",
            found.return_at_higher_costs, 0.0,
        ),
        at_least(
            "neighbours", "Part of the settings beside it that also earn", found.profitable_neighbours,
            float(marks.min_profitable_neighbours),
        ),
        at_most("drawdown", "Largest fall", found.drawdown, float(marks.max_drawdown)),
    ]  # fmt: skip
    if marks.must_beat_benchmark_sharpe:
        gates.append(
            above(
                "benchmark", "Sharpe ratio against buying and holding", found.sharpe, found.benchmark_sharpe
            )
        )
    return tuple(gates)


def judge_final(
    total_return: float | None, drawdown: float | None, trades: int, marks: Marks
) -> tuple[Gate, ...]:
    """The final test only confirms. It is short, so it has fewer marks (my choice)."""
    earns = total_return is not None and total_return > 0
    falls = drawdown is not None and drawdown <= float(marks.max_drawdown)
    return (
        Gate("final_trades", "Closed trades in the final test", trades, 1, trades >= 1),
        Gate("final_return", "Return of the final test after costs", total_return, 0.0, earns),
        Gate("final_drawdown", "Largest fall in the final test", drawdown, float(marks.max_drawdown), falls),
    )
