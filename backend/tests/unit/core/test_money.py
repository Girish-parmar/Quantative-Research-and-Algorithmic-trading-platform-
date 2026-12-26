import ast
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.core import domain, money
from quantdesk.core.money import Currency, CurrencyMismatchError, InvalidAmountError, Money, to_decimal

cents = st.decimals(min_value=-(10**12), max_value=10**12, places=2, allow_nan=False, allow_infinity=False)


@pytest.mark.parametrize(
    "bad", [0.1, 1.0, float("nan"), True, None, "abc", "", "NaN", "Infinity", Decimal("NaN")]
)
def test_bad_amounts_are_refused(bad: object) -> None:
    with pytest.raises(InvalidAmountError):
        to_decimal(bad)
    with pytest.raises(InvalidAmountError):
        Money(bad, Currency.USD)  # type: ignore[arg-type]


def test_multiplying_by_a_float_is_refused() -> None:
    with pytest.raises(InvalidAmountError):
        Money(Decimal(10), Currency.USD) * 0.5  # type: ignore[operator]


def test_the_classic_float_mistake_does_not_happen() -> None:
    total = Money("0.1", Currency.USD) + Money("0.2", Currency.USD)
    assert total == Money("0.3", Currency.USD)
    assert isinstance(total.amount, Decimal)


@given(cents, cents)
def test_adding_then_subtracting_returns_exactly(a: Decimal, b: Decimal) -> None:
    first, second = Money(a, Currency.USD), Money(b, Currency.USD)
    assert first + second - second == first
    assert first + second == second + first


def test_currencies_never_mix() -> None:
    dollars, rupees = Money(1, Currency.USD), Money(1, Currency.INR)
    for action in (lambda: dollars + rupees, lambda: dollars - rupees, lambda: dollars < rupees):
        with pytest.raises(CurrencyMismatchError):
            action()
    assert dollars != rupees


def test_rounding_happens_only_when_asked() -> None:
    price = Money("1.005", Currency.USD)
    assert (price * 1).amount == Decimal("1.005")
    assert price.rounded().amount == Decimal("1.01")
    assert Money("-1.005", Currency.USD).rounded().amount == Decimal("-1.01")


@pytest.mark.parametrize("module", [money, domain])
def test_money_code_has_no_float(module: object) -> None:
    tree = ast.parse(Path(str(getattr(module, "__file__", ""))).read_text(encoding="utf-8"))
    literals = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, float)]
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "float"]
    fields = [
        n for n in ast.walk(tree) if isinstance(n, ast.AnnAssign) and "float" in ast.unparse(n.annotation)
    ]
    assert not literals + calls + fields
