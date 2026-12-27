"""What other modules may use."""

from typing import Protocol

from quantdesk.core.domain import Signal
from quantdesk.sizing.models import Method, Sized, SizingSnapshot


class PositionSizer(Protocol):
    def size(self, method: Method, signal: Signal, snapshot: SizingSnapshot) -> Sized: ...
