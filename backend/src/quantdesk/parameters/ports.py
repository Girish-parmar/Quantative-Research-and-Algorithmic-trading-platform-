"""What other modules may use."""

from typing import Protocol
from uuid import UUID

from quantdesk.parameters.models import ParameterSet


class ParameterSetReader(Protocol):
    async def get(self, set_id: UUID) -> ParameterSet: ...
