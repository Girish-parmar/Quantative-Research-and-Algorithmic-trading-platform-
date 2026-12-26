"""What other modules may use."""

from typing import Protocol

from quantdesk.operations.models import HealthReport


class HealthReader(Protocol):
    async def report(self) -> HealthReport: ...
