"""Allows only listed state changes."""

from collections.abc import Mapping, Set
from enum import StrEnum
from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class ForbiddenTransitionError(InputError):
    """The state change is not in the table."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_WRONG_STATE,)


class StateMachine[S: StrEnum]:
    def __init__(self, name: str, table: Mapping[S, Set[S]]) -> None:
        if not table:
            raise ValueError(f"{name}: the table is empty")
        missing = [str(state) for state in type(next(iter(table))) if state not in table]
        if missing:
            raise ValueError(f"{name}: no entry for {', '.join(missing)}")
        self._name = name
        self._table = {state: frozenset(targets) for state, targets in table.items()}

    def move(self, current: S, new: S) -> S:
        if new not in self._table[current]:
            raise ForbiddenTransitionError(f"{self._name}: {current} -> {new}")
        return new

    def is_final(self, state: S) -> bool:
        return not self._table[state]
