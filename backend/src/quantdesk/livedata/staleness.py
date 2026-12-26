"""Decides whether a price may be used. Every doubt means no."""

from datetime import datetime, timedelta

from quantdesk.core.errors import ErrorCode
from quantdesk.livedata.errors import UnusablePriceError
from quantdesk.livedata.models import LivePrice, PriceStatus

_CLOCK_DIFFERENCE = timedelta(seconds=1)
"""A price can seem to come from the future by this much, because two clocks are never equal."""

_REASONS = {
    PriceStatus.STALE: ("The price is too old.", ErrorCode.DATA_STALE),
    PriceStatus.CLOSED: ("The market is closed.", ErrorCode.DATA_STALE),
    PriceStatus.MISSING: ("There is no live price.", ErrorCode.DATA_STALE),
    PriceStatus.GAP: ("Some prices were missed and are not filled in yet.", ErrorCode.DATA_GAP),
    PriceStatus.BAD: ("The bid and ask are missing or make no sense.", ErrorCode.DATA_BAD_PRICE),
}


def judge(price: LivePrice | None, now: datetime, max_age: timedelta, *, is_open: bool) -> PriceStatus:
    if price is None:
        return PriceStatus.MISSING
    if not is_open:
        return PriceStatus.CLOSED
    if price.gap_since is not None:
        return PriceStatus.GAP
    if price.bid is None or price.ask is None or not 0 < price.bid <= price.ask:
        return PriceStatus.BAD
    if price.priced_at > now + _CLOCK_DIFFERENCE:
        return PriceStatus.BAD
    return PriceStatus.FRESH if now - price.priced_at <= max_age else PriceStatus.STALE


def require_fresh(price: LivePrice | None, status: PriceStatus) -> LivePrice:
    if price is not None and status is PriceStatus.FRESH:
        return price
    message, code = _REASONS.get(status, _REASONS[PriceStatus.MISSING])
    raise UnusablePriceError(message, action="New entries wait until the price is fresh again.", code=code)
