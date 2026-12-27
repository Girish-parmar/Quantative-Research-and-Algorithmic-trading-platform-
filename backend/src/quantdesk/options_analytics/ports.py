"""What this module needs, and what other modules may use."""

from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantdesk.history.models import Adjustment
from quantdesk.instruments.models import Kind
from quantdesk.options_analytics.models import OptionsReport, RotationReport, SeasonalityReport


class OptionsReader(Protocol):
    async def report(
        self, underlying_id: UUID, source: str, adjustment: Adjustment, *, as_of: datetime
    ) -> OptionsReport: ...

    async def seasonality(
        self, instrument_id: UUID, source: str, adjustment: Adjustment, *, as_of: datetime
    ) -> SeasonalityReport: ...

    async def rotation(
        self, instrument_id: UUID, benchmark_id: UUID, source: str, adjustment: Adjustment, *, as_of: datetime
    ) -> RotationReport: ...


class EntryCheck(Protocol):
    """The liquidity rules of the owner. Joined to them in the wiring."""

    def refusal(
        self, kind: Kind, amount: Decimal, price: Decimal, daily_volume: Decimal, daily_volatility: Decimal
    ) -> str | None:
        """Why an order for this amount of money must not be made. None if it may."""
