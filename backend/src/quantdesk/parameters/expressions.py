"""Safe formulas. A small reader for a fixed grammar; no Python code is ever run.

condition: comparisons joined with and, or, not
comparison: < <= > >= == != between two numbers
number: + - * / and brackets, min, max, abs, sqrt, if(condition, number, number)
names: letters, digits and _, optionally after a $
"""

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal
from operator import add, eq, ge, gt, le, lt, mul, ne, sub, truediv
from typing import Any

from quantdesk.parameters.errors import FormulaError

MAX_LENGTH = 500
_MAX_DEPTH = 25

type Value = Decimal | bool
type _Values = Mapping[str, Decimal]

_TOKEN = re.compile(
    r"\s*(?:([0-9]+(?:\.[0-9]+)?|\.[0-9]+)|\$?([a-z][a-z0-9_]*)|(<=|>=|==|!=|[-+*/(),<>]))", re.ASCII
)
_COMPARE = {"<": lt, "<=": le, ">": gt, ">=": ge, "==": eq, "!=": ne}
_SUM = {"+": add, "-": sub}
_PRODUCT = {"*": mul, "/": truediv}
_FUNCTIONS: dict[str, tuple[int, int, Callable[..., Decimal]]] = {
    "min": (2, 10, min),
    "max": (2, 10, max),
    "abs": (1, 1, abs),
    "sqrt": (1, 1, Decimal.sqrt),
}
RESERVED = frozenset({"and", "or", "not", "if", *_FUNCTIONS})


@dataclass(frozen=True, slots=True)
class _Node:
    """A part of a formula. Its kind is known before any value is, so mistakes are found early."""

    is_condition: bool
    run: Callable[[_Values], Any]


def _tokens(text: str) -> list[str]:
    found, position, text = [], 0, text.rstrip(" \t\n")
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise FormulaError(f"This character is not allowed at position {position + 1}.")
        found.append(match[1] or match[2] or match[3])
        position = match.end()
    return found


class _Reader:
    def __init__(self, text: str, allowed_names: Collection[str]) -> None:
        self._tokens = _tokens(text)
        self._position = 0
        self._depth = 0
        self._allowed = allowed_names
        self.names: set[str] = set()

    def read(self) -> _Node:
        node = self._either()
        if self._next is not None:
            raise FormulaError(f"'{self._next}' was not expected here.")
        return node

    @property
    def _next(self) -> str | None:
        return self._tokens[self._position] if self._position < len(self._tokens) else None

    def _take(self, *wanted: str) -> str | None:
        token = self._next
        if token is None or token not in wanted:
            return None
        self._position += 1
        return token

    def _expect(self, wanted: str) -> None:
        if self._take(wanted) is None:
            raise FormulaError(f"'{wanted}' is missing.")

    def _go_deeper(self) -> None:
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            raise FormulaError("The formula has too many levels.")

    @staticmethod
    def _need(node: _Node, *, condition: bool) -> _Node:
        if node.is_condition != condition:
            raise FormulaError("A condition is needed here." if condition else "A number is needed here.")
        return node

    # ---- conditions ----

    def _either(self) -> _Node:
        return self._joined("or", self._both, any)

    def _both(self) -> _Node:
        return self._joined("and", self._opposite, all)

    def _joined(self, word: str, part: Callable[[], _Node], combine: Callable[..., bool]) -> _Node:
        parts = [part()]
        while self._take(word):
            parts.append(part())
        if len(parts) == 1:
            return parts[0]
        runs = [self._need(item, condition=True).run for item in parts]
        return _Node(True, lambda values: combine(run(values) for run in runs))

    def _opposite(self) -> _Node:
        if not self._take("not"):
            return self._comparison()
        self._go_deeper()
        inner = self._need(self._opposite(), condition=True).run
        self._depth -= 1
        return _Node(True, lambda values: not inner(values))

    def _comparison(self) -> _Node:
        left = self._chain(self._product, _SUM)
        sign = self._take(*_COMPARE)
        if sign is None:
            return left
        right = self._chain(self._product, _SUM)
        first, second = (self._need(side, condition=False).run for side in (left, right))
        compare = _COMPARE[sign]
        return _Node(True, lambda values: compare(first(values), second(values)))

    # ---- numbers ----

    def _product(self) -> _Node:
        return self._chain(self._signed, _PRODUCT)

    def _chain(self, part: Callable[[], _Node], signs: Mapping[str, Callable[..., Decimal]]) -> _Node:
        first = part()
        rest: list[tuple[Callable[..., Decimal], Callable[[_Values], Decimal]]] = []
        while sign := self._take(*signs):
            rest.append((signs[sign], self._need(part(), condition=False).run))
        if not rest:
            return first
        start = self._need(first, condition=False).run

        def run(values: _Values) -> Decimal:
            result: Decimal = start(values)
            for apply, number in rest:
                result = apply(result, number(values))
            return result

        return _Node(False, run)

    def _signed(self) -> _Node:
        if not self._take("-"):
            return self._atom()
        self._go_deeper()
        inner = self._need(self._signed(), condition=False).run
        self._depth -= 1
        return _Node(False, lambda values: -inner(values))

    def _atom(self) -> _Node:
        token = self._next
        if token is None:
            raise FormulaError("The formula ends too early.")
        self._position += 1
        if token[0] in "0123456789.":
            number = Decimal(token)
            return _Node(False, lambda _: number)
        if token == "(":  # noqa: S105 - a bracket, not a password
            return self._inside(self._either)
        if token == "if":  # noqa: S105
            self._expect("(")
            return self._inside(self._choice)
        if token in _FUNCTIONS:
            self._expect("(")
            return self._inside(lambda: self._function(token))
        if token in self._allowed and token not in RESERVED:
            self.names.add(token)
            return _Node(False, lambda values: values[token])
        raise FormulaError(f"'{token}' is not a known name or was not expected here.")

    def _inside(self, part: Callable[[], _Node]) -> _Node:
        self._go_deeper()
        node = part()
        self._depth -= 1
        self._expect(")")
        return node

    def _choice(self) -> _Node:
        """Only the chosen side is worked out, so `if(x == 0, 0, 1 / x)` is safe."""
        question = self._need(self._either(), condition=True).run
        self._expect(",")
        yes = self._need(self._either(), condition=False).run
        self._expect(",")
        no = self._need(self._either(), condition=False).run
        return _Node(False, lambda values: yes(values) if question(values) else no(values))

    def _function(self, name: str) -> _Node:
        fewest, most, function = _FUNCTIONS[name]
        inputs = [self._need(self._either(), condition=False).run]
        while self._take(","):
            inputs.append(self._need(self._either(), condition=False).run)
        if not fewest <= len(inputs) <= most:
            raise FormulaError(f"'{name}' has the wrong number of inputs.")
        return _Node(False, lambda values: function(*(item(values) for item in inputs)))


class Formula:
    """Read once, then used many times. `names` lists the inputs it needs."""

    def __init__(self, text: str, allowed_names: Collection[str]) -> None:
        if len(text) > MAX_LENGTH:
            raise FormulaError(f"A formula can have at most {MAX_LENGTH} characters.")
        reader = _Reader(text, allowed_names)
        self._node = reader.read()
        self.text = text
        self.names = frozenset(reader.names)

    @property
    def is_condition(self) -> bool:
        return self._node.is_condition

    def evaluate(self, values: Mapping[str, Decimal]) -> Value:
        for name in self.names:
            value = values.get(name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise FormulaError(f"'{name}' has no exact value.")
        try:
            result: Value = self._node.run(values)
        except ArithmeticError:
            raise FormulaError("The formula has no answer for these values.") from None
        return result
