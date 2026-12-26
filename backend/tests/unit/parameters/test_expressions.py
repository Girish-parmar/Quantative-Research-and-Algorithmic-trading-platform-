import ast
from decimal import Decimal as D
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.parameters import expressions
from quantdesk.parameters.errors import FormulaError
from quantdesk.parameters.expressions import MAX_LENGTH, Formula

NAMES = {"fast": D(20), "slow": D(100), "price": D("10.5")}


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("1 + 2 * 3", D(7)), ("(1 + 2) * 3", D(9)), ("10 - 4 - 3", D(3)), ("8 / 4 / 2", D(1)),
        ("-price + 1", D("-9.5")), ("--1", D(1)), ("0.1 + 0.2", D("0.3")), (".5 * 2", D(1)),
        ("$fast * 2", D(40)), ("min(fast, slow, 5)", D(5)), ("max(1, 2)", D(2)), ("abs(0 - 3)", D(3)),
        ("sqrt(16)", D(4)), ("fast < slow", True), ("fast >= 20 and not slow == 1", True),
        ("fast > slow or price != 10.5", False), ("not 1 > 2 and 2 > 1", True),
        ("if(fast < slow, 1, 2)", D(1)), ("if(slow == 0, 0, fast / slow)", D("0.2")),
    ],
)  # fmt: skip
def test_answers(text: str, answer: object) -> None:
    result = Formula(text, NAMES).evaluate(NAMES)
    assert result == answer
    assert type(result) is type(answer)


@pytest.mark.parametrize(
    "text",
    [
        "__import__('os').system('id')", "open('/etc/passwd')", "eval('1')", "fast.__class__", "().__class__",
        "[x for x in (1,2)]", "lambda: 1", "fast[0]", "'text'", '"text"', "f'{fast}'", "print(1)",
        "getattr(fast, 1)",
        "a = 1", "fast; slow", "import os", "fast ** 2", "2 ** 9999999", "1 if 1 else 2", "@fast", "__name__",
        "exit()", "globals()", "\\x41", "fast\n+\x00slow", "http://example.com", "1e9", "0x10", "1_000",
        "\uff15 + 1",
        "\uff46ast", "min", "sqrt", "breakpoint()",
    ],
)  # fmt: skip
def test_nothing_outside_the_small_grammar_is_accepted(text: str) -> None:
    with pytest.raises(FormulaError):
        Formula(text, NAMES)


@pytest.mark.parametrize(
    "text",
    ["", " ", "1 +", "(1", "1)", "1 2", "unknown + 1", "min()", "abs(1, 2)", "1 < 2 < 3", "if(1 < 2, 1)",
        "* 1", "1 ,2"],
)  # fmt: skip
def test_mistakes_are_explained(text: str) -> None:
    with pytest.raises(FormulaError) as caught:
        Formula(text, NAMES)
    assert caught.value.message


@pytest.mark.parametrize(
    "text",
    [
        "fast and slow",
        "1 + (1 < 2)",
        "not 1",
        "if(1, 2, 3)",
        "-(1 < 2)",
        "min(1 < 2, 1)",
        "(1 < 2) == (1 < 2)",
    ],
)
def test_numbers_and_conditions_do_not_mix(text: str) -> None:
    with pytest.raises(FormulaError):
        Formula(text, NAMES).evaluate(NAMES)


@pytest.mark.parametrize("text", ["1 / 0", "fast / (slow - 100)", "sqrt(0 - 1)", "0 / 0"])
def test_no_answer_is_an_error_not_a_number(text: str) -> None:
    with pytest.raises(FormulaError, match="no answer"):
        Formula(text, NAMES).evaluate(NAMES)


def test_huge_or_deep_formulas_stop_early() -> None:
    for text in (
        "(" * 200 + "1" + ")" * 200,
        "-" * 400 + "1",
        "not " * 100 + "1 < 2",
        "1" * (MAX_LENGTH + 1),
    ):
        with pytest.raises(FormulaError):
            Formula(text, NAMES)
    long = "+".join(["1"] * (MAX_LENGTH // 2))
    assert Formula(long, NAMES).evaluate(NAMES) == MAX_LENGTH // 2


def test_a_missing_or_inexact_input_is_refused() -> None:
    formula = Formula("fast + slow", NAMES)
    assert formula.names == {"fast", "slow"}
    for values in ({"fast": D(1)}, {"fast": D(1), "slow": 1.5}, {"fast": D(1), "slow": D("NaN")}):
        with pytest.raises(FormulaError):
            formula.evaluate(values)  # type: ignore[arg-type]


@given(st.text(max_size=60))
def test_any_text_gives_an_answer_or_a_formula_error(text: str) -> None:
    try:
        Formula(text, NAMES).evaluate(NAMES)
    except FormulaError:
        return


def test_the_code_itself_has_no_way_to_run_python() -> None:
    tree = ast.parse(Path(expressions.__file__).read_text(encoding="utf-8"))
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not used & {"eval", "exec", "compile", "getattr", "open", "globals", "__import__", "vars"}
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert not {"os", "sys", "ast", "subprocess", "socket", "importlib", "builtins"} & modules
