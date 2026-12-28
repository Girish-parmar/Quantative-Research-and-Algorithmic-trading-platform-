"""What a search needs from others."""

from typing import Protocol
from uuid import UUID

from quantdesk.parameters.models import Space


class Spaces(Protocol):
    async def space_of(self, version_id: UUID) -> Space:
        """The parameters of a strategy with their ranges."""
