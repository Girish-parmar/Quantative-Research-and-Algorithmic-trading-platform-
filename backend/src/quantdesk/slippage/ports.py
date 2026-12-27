"""What other modules may use."""

from datetime import datetime
from decimal import Decimal
from typing import Protocol

from quantdesk.core.domain import Mode, Side
from quantdesk.instruments.models import Instrument
from quantdesk.slippage.models import Expected, Market


class PriceExpectation(Protocol):
    async def expect(
        self,
        item: Instrument,
        side: Side,
        quantity: Decimal,
        market: Market,
        mode: Mode,
        *,
        as_of: datetime,
        closing: bool = False,
    ) -> Expected:
        """Raise IlliquidError if the order must not be made."""
