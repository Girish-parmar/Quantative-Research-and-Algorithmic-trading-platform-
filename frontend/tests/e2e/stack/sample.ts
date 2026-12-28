import { python } from "./stack";

/**
 * Made-up prices of four shares until yesterday. EDGE has a planted pattern, so that a strategy finds something.
 * MILD has a weaker one, that a model can learn. With the one of EDGE a model would refuse to learn.
 * EDGE also has options, with some days that are missing. EMPTY has no prices at all.
 */
const PRICES = `
import asyncio, os
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo
import numpy as np
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right, Source
from quantdesk.options_analytics.models import ContractDay, OpenInterestDay
from quantdesk.volatility.models import OptionQuote, QuoteDay
from quantdesk.volatility.pricing import Terms, american_price

def third_friday(year, month):
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)

async def options(c, share, days, now):
    """Quotes and open interest of 45 days. Four of the days are missing."""
    zone = ZoneInfo("America/New_York")
    begin = days[0][0].opens
    months = [(begin.year + (begin.month - 1 + k) // 12, (begin.month - 1 + k) % 12 + 1) for k in range(7)]
    around = round(days[-1][1] / 5) * 5
    chain = []
    for expiry in (third_friday(*m) for m in months):
        for strike in range(around - 30, around + 31, 5):
            for right in Right:
                name = OptionName("EDGE", expiry, right, D(strike)).compact
                item = Instrument(uuid4(), Kind.OPTION, name, "OPRA", "USD", D(100), D("0.01"), begin - timedelta(days=30),
                    underlying_id=share, expiry=expiry, strike=D(strike), right=right)
                await c.instruments.add(item, {Source.ALPACA: name})
                chain.append(item)
    ends = {o.id: datetime.combine(o.expiry, time(16), zone) for o in chain}
    for n, (day, spot) in enumerate(days):
        if n in (12, 13, 30, 38):
            continue
        moment = day.closes - timedelta(minutes=15)
        live = [o for o in chain if ends[o.id].date() > moment.astimezone(zone).date()]
        flat = lambda value: np.full(len(live), value)
        terms = Terms(np.array([o.right is Right.CALL for o in live]), flat(spot), np.array([float(o.strike) for o in live]),
            np.array([(ends[o.id] - moment) / timedelta(days=365) for o in live]), flat(0.04), flat(0.01))
        prices = american_price(terms, flat(0.22 + 0.05 * np.sin(n / 7)))
        quotes = tuple(OptionQuote(o.id, D(str(round(max(p - 0.02, 0.01), 4))), D(str(round(max(p, 0.01) + 0.02, 4)))) for o, p in zip(live, prices.tolist()))
        await c.volatility.record(QuoteDay(share, moment, moment, D(str(round(spot, 4))), 0.04, 0.01, "sample", quotes))
        morning = c.calendar.next_session(day.closes).opens - timedelta(minutes=90)
        if morning < now:
            counts = tuple(ContractDay(o.id, 1000 + (15 * n if o.right is Right.CALL else 5 * n), 100 + n) for o in live)
            await c.options_analytics.record(OpenInterestDay(share, day.opens.astimezone(zone).date(), morning, "sample", counts))

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    now = c.clock.now()
    days = [d for d in c.calendar.sessions(now - timedelta(days=1280), now) if d.closes < now]
    try:
        for n, name in enumerate(["EDGE", "CALM", "WILD", "MILD"]):
            key = UUID(int=0xACBE00 + n)
            since = datetime(2020, 1, 1, tzinfo=UTC)
            await c.instruments.add(Instrument(key, Kind.SHARE, name, "NYSE", "USD", D(1), D("0.01"), since), {})
            noise = np.random.default_rng(11 + n).normal(0, 0.007 * min(n + 1, 3), len(days))
            price, change, before, rows = 100.0, 0.0, 100.0, []
            for day, step in zip(days, noise):
                change = {0: 0.75, 3: 0.45}.get(n, 0) * change + float(step)
                price *= 1 + change
                prices = (before, max(before, price) * 1.003, min(before, price) * 0.997, price)
                rows.append(RawBar(day.opens, day.closes, *(D(str(round(x, 2))) for x in prices), D(10**7)))
                before = price
            series = Series(key, Timeframe.D1, "sample", Adjustment.SPLIT)
            incoming = Incoming(series, days[0].opens, days[-1].closes, tuple(rows), ((b"made up", "csv"),))
            await c.history.save(incoming, by=UUID(int=1), accept_reason="made up for a test")
            if n == 0:
                await options(c, key, [(d, float(r.close)) for d, r in zip(days, rows)][-45:], now)
        empty = Instrument(UUID(int=0xACBEFF), Kind.SHARE, "EMPTY", "NYSE", "USD", D(1), D("0.01"), since)
        await c.instruments.add(empty, {})
    finally:
        await c.close()

asyncio.run(main())
`;

export function sampleData(): void {
  python(PRICES);
}
