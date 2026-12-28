"""Expected fill prices for backtests, checks before an order, and reports."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from quantdesk.core.config import OrderLimits
from quantdesk.core.database import Database
from quantdesk.core.domain import Mode, Side
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.slippage.calibration import Fit, Observation, fit
from quantdesk.slippage.errors import SlippageError
from quantdesk.slippage.liquidity import Limits, check_liquidity
from quantdesk.slippage.models import (
    START_K,
    Expected,
    Market,
    SlippageModel,
    SpreadSlippage,
    SquareRootImpact,
    expected_price,
)
from quantdesk.slippage.repository import SlippageRepository

_NEWEST_FILLS = 1000
"""Older fills say little about today's market (my choice)."""


class SlippageService:
    def __init__(self, database: Database, instruments: InstrumentReader, limits: OrderLimits) -> None:
        self._database = database
        self._instruments = instruments
        self._limits = Limits(limits.max_share_of_daily_volume, limits.max_option_spread)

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
        """The price this order would probably get. Refuses what trades too little."""
        check_liquidity(item.kind, side, quantity, market, self._limits, closing=closing)
        strength = await self.strength(item.kind, mode, as_of=as_of)
        sized = bool(market.daily_volume) and market.daily_volatility is not None
        model: SlippageModel = SquareRootImpact(strength.k) if sized else SpreadSlippage()
        price = expected_price(model, side, quantity, market, item.tick_size)
        return Expected(price, model.share(quantity, market), strength.k, strength.fills, sized)

    async def strength(self, kind: Kind, mode: Mode, *, as_of: datetime) -> Fit:
        """The fitted value, or the starting guess while there are too few fills.

        Only a live fill can lower it. A paper fill moves no market, so it proves nothing good.
        """
        async with self._database.transaction() as session:
            seen = await SlippageRepository(session).seen(kind, mode, as_of, _NEWEST_FILLS)
        found = fit(seen)
        if found is None:
            return Fit(START_K, 0, Decimal(1))
        if mode is Mode.LIVE:
            return found
        return Fit(max(found.k, START_K), found.fills, found.real_against_expected)

    async def record_fill(
        self, fill_id: str, instrument_id: UUID, seen: Observation, mode: Mode, filled_at: datetime
    ) -> None:
        """A fill without a complete market is refused, because nothing can be learned from it."""
        if seen.market.bid is None or seen.quantity <= 0:
            raise SlippageError("This fill has no bid or no quantity.")
        # Both raise an error if something is missing.
        _ = seen.market.middle, seen.market.size_effect(seen.quantity)
        item = await self._instruments.get(instrument_id, filled_at)
        async with self._database.transaction() as session:
            await SlippageRepository(session).add(fill_id, instrument_id, item.kind, seen, mode, filled_at)
