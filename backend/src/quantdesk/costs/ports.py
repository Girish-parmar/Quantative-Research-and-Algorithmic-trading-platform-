"""What other modules may use."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol

from quantdesk.core.domain import Side
from quantdesk.costs.models import HoldingCost, OrderCosts
from quantdesk.instruments.models import Instrument


class CostModel(Protocol):
    def order(
        self, broker: str, item: Instrument, side: Side, quantity: Decimal, price: Decimal, day: date
    ) -> OrderCosts: ...

    def total(self, orders: Sequence[OrderCosts]) -> Decimal:
        """What one account pays for all its orders of one day."""

    def margin_interest(self, broker: str, loan: Decimal, day: date, *, days: int = 1) -> HoldingCost: ...

    def borrow_fee(
        self, broker: str, shares: Decimal, price: Decimal, yearly_rate: Decimal, day: date, *, days: int = 1
    ) -> HoldingCost: ...
