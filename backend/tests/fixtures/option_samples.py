"""A made-up share with a chain of options. The prices come from our own formula, plus a spread."""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right, Source
from quantdesk.market_events.providers.us import UsCalendar
from quantdesk.volatility.models import DayVolatility, OptionQuote, QuoteDay
from quantdesk.volatility.pricing import Terms, american_price
from quantdesk.volatility.repository import VolatilityRepository

CALENDAR = UsCalendar()
NEW_YORK = ZoneInfo("America/New_York")
SOURCE = "sample"


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), NEW_YORK).astimezone(UTC)


def option(share: UUID, symbol: str, expiry: date, strike: D, right: Right, **changes: object) -> Instrument:
    name = OptionName(symbol, expiry, right, strike)
    values: dict[str, object] = {
        "id": uuid4(), "kind": Kind.OPTION, "symbol": name.compact, "exchange": "OPRA", "currency": "USD",
        "multiplier": D(100), "tick_size": D("0.01"), "valid_from": datetime(2020, 1, 1, tzinfo=UTC),
        "underlying_id": share, "expiry": expiry, "strike": strike, "right": right,
    }  # fmt: skip
    return Instrument(**(values | changes))  # type: ignore[arg-type]


async def add_options(
    container: Container, share: UUID, expiries: Sequence[date], strikes: Sequence[int], symbol: str = "ACME"
) -> list[Instrument]:
    found = [option(share, symbol, e, D(k), r) for e in expiries for k in strikes for r in Right]
    for item in found:
        await container.instruments.add(item, {Source.ALPACA: item.symbol})
    return found


def quotes_at(
    options: Sequence[Instrument], moment: datetime, spot: float, volatility: Callable[[Instrument], float]
) -> tuple[OptionQuote, ...]:
    """Bid and ask 2 cents around the price."""
    live = [o for o in options if o.expiry and at(o.expiry, 16) > moment]

    def column(value: Callable[[Instrument], float]) -> np.ndarray[tuple[int], np.dtype[np.float64]]:
        return np.array([value(o) for o in live], dtype=np.float64)

    terms = Terms(
        np.array([o.right is Right.CALL for o in live]),
        column(lambda _: spot),
        column(lambda o: float(o.strike or 0)),
        column(lambda o: (at(o.expiry or date.max, 16) - moment) / timedelta(days=365)),
        column(lambda _: 0.04),
        column(lambda _: 0.01),
    )
    prices = american_price(terms, column(volatility))
    return tuple(
        OptionQuote(o.id, D(str(round(p - 0.02, 4))), D(str(round(p + 0.02, 4))))
        for o, p in zip(live, prices.tolist(), strict=True)
    )


def quote_day(
    share: UUID, day: date, spot: float, quotes: tuple[OptionQuote, ...], available_at: datetime | None = None
) -> QuoteDay:
    moment = at(day, 15, 45)
    return QuoteDay(share, moment, available_at or moment, D(str(round(spot, 4))), 0.04, 0.01, SOURCE, quotes)


async def save_daily_bars(
    container: Container, share: UUID, start: datetime, end: datetime, prices: Sequence[Sequence[float]]
) -> None:
    """One row of open, high, low, close for each trading day."""
    sessions = CALENDAR.sessions(start, end)
    bars = []
    for session, row in zip(sessions, prices, strict=True):
        opened, high, low, close = (D(str(round(price, 4))) for price in row)
        bars.append(RawBar(session.opens, session.closes, opened, high, low, close, D(1_000_000)))
    series = Series(share, Timeframe.D1, SOURCE, Adjustment.RAW)
    batch = await container.history.save(
        Incoming(series, start, end, tuple(bars), ()), by=None, accept_reason="made-up sample"
    )
    assert batch.accepted, batch.findings


def daily_prices(count: int, seed: int = 4, yearly: float = 0.2) -> list[list[float]]:
    random = np.random.default_rng(seed)
    steps = random.normal(0, yearly / np.sqrt(252 * 50), (count, 50))
    path = 100 * np.exp(np.cumsum(steps).reshape(count, 50))
    return [[p[0], p.max(), p.min(), p[-1]] for p in path]


async def keep_levels(container: Container, share: UUID, levels: Mapping[date, float]) -> None:
    """Ready answers for many days, straight into the database."""
    async with container.database.transaction() as session:
        for day, level in levels.items():
            q = quote_day(share, day, 100, ())
            times = (q.quoted_at, q.available_at)
            item = DayVolatility(share, day, *times, q.underlying_price, 0.04, 0.01, SOURCE, level, "", ())
            await VolatilityRepository(session).add(item)
