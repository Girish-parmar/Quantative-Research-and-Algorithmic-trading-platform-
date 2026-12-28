"""The approval states of one version, and who or what may change them."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from quantdesk.core.errors import ErrorCode
from quantdesk.strategies.errors import StrategyError


class State(StrEnum):
    DRAFT = "draft"
    TESTED = "tested"
    VALIDATED = "validated"
    PAPER = "paper"
    AWAITING_APPROVAL = "awaiting_approval"
    LIVE = "live"
    PAUSED = "paused"
    RETIRED = "retired"


_NEXT: dict[State, frozenset[State]] = {
    State.DRAFT: frozenset({State.TESTED, State.RETIRED}),
    State.TESTED: frozenset({State.VALIDATED, State.RETIRED}),
    State.VALIDATED: frozenset({State.PAPER, State.RETIRED}),
    State.PAPER: frozenset({State.AWAITING_APPROVAL, State.PAUSED, State.RETIRED}),
    State.AWAITING_APPROVAL: frozenset({State.PAPER, State.LIVE, State.PAUSED, State.RETIRED}),
    State.LIVE: frozenset({State.PAUSED, State.RETIRED}),
    State.PAUSED: frozenset({State.PAPER, State.RETIRED}),
    State.RETIRED: frozenset(),
}
"""A paused version always goes back to paper first."""
NEEDS_EVIDENCE = frozenset({State.TESTED, State.VALIDATED, State.AWAITING_APPROVAL})
"""A saved test result has to show it. A person cannot simply say so."""


@dataclass(frozen=True, slots=True)
class StateChange:
    version_id: UUID
    number: int
    state: State
    changed_by: UUID
    changed_at: datetime
    reason: str
    evidence_id: UUID | None


def check_move(now: State, new: State, reason: str) -> None:
    if new is State.LIVE:
        raise StrategyError("Live trading cannot be turned on.", code=ErrorCode.INPUT_WRONG_STATE)
    if new not in _NEXT[now]:
        allowed = ", ".join(sorted(_NEXT[now] - {State.LIVE})) or "nothing"
        raise StrategyError(
            f"A version that is '{now}' cannot become '{new}'. It can become: {allowed}.",
            code=ErrorCode.INPUT_WRONG_STATE,
        )
    if not reason.strip():
        raise StrategyError("Write a short reason.")
