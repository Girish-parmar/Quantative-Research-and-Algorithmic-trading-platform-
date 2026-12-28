"""Strategies written in Python.

The code is one function. It gets the finished bars and says for every bar what it thinks:

    def compute(bars, parameters):
        up = bars.close > parameters["level"]
        return {"entry": up, "exit": ~up}

It is saved as a custom indicator with the outputs `entry` and `exit`. So it runs in the same closed
process, passes the same test for looking ahead, and only answers a question. It cannot place an order.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from quantdesk.indicators.models import CustomKind, Draft, IndicatorInfo
from quantdesk.strategies.schema import Document, read

OUTPUTS = ("entry", "exit")


class CodeStore(Protocol):
    async def save(self, draft: Draft, *, by: UUID) -> IndicatorInfo: ...


@dataclass(frozen=True, slots=True)
class PythonStrategy:
    code_name: str
    """Small letters, digits and '_'. The code is saved under this name."""
    text: str
    warmup_bars: int
    document: dict[str, object]
    """A normal strategy with one set. The code gives its `entry` and `exit`, so those are left out."""


async def to_document(strategy: PythonStrategy, code: CodeStore, *, by: UUID) -> Document:
    """Save the code, and join it to a normal strategy that uses exactly this version of it."""
    sets = strategy.document.get("sets")
    one = dict(sets[0]) if isinstance(sets, list) and len(sets) == 1 and isinstance(sets[0], dict) else {}
    placeholder = {"left": {"price": "close"}, "op": ">", "right": 0}
    draft = read({**strategy.document, "sets": [{**one, "entry": placeholder, "exit": placeholder}]})
    space = draft.space
    info = await code.save(
        Draft(strategy.code_name, CustomKind.PYTHON, strategy.text, space, OUTPUTS, strategy.warmup_bars),
        by=by,
    )

    def says(output: str) -> dict[str, object]:
        values = {name: f"${name}" for name in draft.parameters}
        left = {"indicator": info.name, "version": info.version, "output": output, **values}
        return {"left": left, "op": ">", "right": 0.5}

    return read({**strategy.document, "sets": [{**one, "entry": says("entry"), "exit": says("exit")}]})
