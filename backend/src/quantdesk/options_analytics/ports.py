"""What other modules may use."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.history.models import Adjustment
from quantdesk.options_analytics.models import OptionsReport


class OptionsReader(Protocol):
    async def report(
        self, underlying_id: UUID, source: str, adjustment: Adjustment, *, as_of: datetime
    ) -> OptionsReport: ...
