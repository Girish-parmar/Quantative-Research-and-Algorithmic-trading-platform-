"""One instrument of each kind."""

from datetime import UTC, date, datetime
from decimal import Decimal as D
from uuid import UUID

from quantdesk.instruments.models import Instrument, Kind, OptionName

SINCE = datetime(2020, 1, 1, tzinfo=UTC)
SHARE = Instrument(UUID(int=1), Kind.ETF, "SPY", "ARCA", "USD", D(1), D("0.01"), SINCE)
FUTURE = Instrument(
    UUID(int=3), Kind.FUTURE, "/ESH27", "CME", "USD", D(50), D("0.25"), SINCE, expiry=date(2027, 3, 19)
)


def option(name: str) -> Instrument:
    parts = OptionName.parse(name)
    return Instrument(
        UUID(int=2),
        Kind.OPTION,
        name,
        "OPRA",
        "USD",
        D(100),
        D("0.01"),
        SINCE,
        underlying_id=SHARE.id,
        expiry=parts.expiry,
        strike=parts.strike,
        right=parts.right,
    )


OPTION = option("SPY270115C00600000")
INDEX_OPTION = option("SPXW270115C06000000")
