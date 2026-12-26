"""Option chains: the contracts of one underlying that can be traded at one moment."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from quantdesk.instruments.models import Instrument, Right


@dataclass(frozen=True, slots=True)
class OptionChain:
    underlying_id: UUID
    as_of: datetime
    contracts: tuple[Instrument, ...]
    hidden_adjusted: int
    """Adjusted contracts deliver something unusual, so they are left out unless asked for."""

    @classmethod
    def build(
        cls,
        underlying_id: UUID,
        as_of: datetime,
        candidates: Iterable[Instrument],
        *,
        include_adjusted: bool = False,
    ) -> "OptionChain":
        open_now = [
            c
            for c in candidates
            if c.underlying_id == underlying_id and c.is_valid(as_of) and not c.is_expired(as_of)
        ]
        shown = [c for c in open_now if include_adjusted or not c.adjusted]
        shown.sort(key=lambda c: (c.expiry, c.strike, c.right, c.symbol))
        return cls(underlying_id, as_of, tuple(shown), len(open_now) - len(shown))

    def expiries(self, *, min_days: int = 0, max_days: int | None = None) -> tuple[date, ...]:
        """Days are counted from the date of `as_of`."""
        today = self.as_of.date()
        found = {c.expiry for c in self.contracts if c.expiry is not None}
        return tuple(
            sorted(
                e
                for e in found
                if (e - today).days >= min_days and (max_days is None or (e - today).days <= max_days)
            )
        )

    def strikes(self, expiry: date) -> tuple[Decimal, ...]:
        return tuple(
            sorted({c.strike for c in self.contracts if c.expiry == expiry and c.strike is not None})
        )

    def nearest_strike(self, expiry: date, price: Decimal) -> Decimal | None:
        return min(self.strikes(expiry), key=lambda strike: (abs(strike - price), strike), default=None)

    def contract(self, expiry: date, strike: Decimal, right: Right) -> Instrument | None:
        wanted = (expiry, strike, right)
        return next((c for c in self.contracts if (c.expiry, c.strike, c.right) == wanted), None)
