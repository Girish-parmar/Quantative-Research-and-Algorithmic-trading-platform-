import { python } from "./stack";

/** Made-up prices of three shares until yesterday. EDGE has a planted pattern, so that a strategy finds something. */
const PRICES = `
import asyncio, os
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID
import numpy as np
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.instruments.models import Instrument, Kind

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    now = c.clock.now()
    days = [d for d in c.calendar.sessions(now - timedelta(days=1280), now) if d.closes < now]
    try:
        for n, name in enumerate(["EDGE", "CALM", "WILD"]):
            key = UUID(int=0xACBE00 + n)
            since = datetime(2020, 1, 1, tzinfo=UTC)
            await c.instruments.add(Instrument(key, Kind.SHARE, name, "NYSE", "USD", D(1), D("0.01"), since), {})
            noise = np.random.default_rng(11 + n).normal(0, 0.007 * (n + 1), len(days))
            price, change, before, rows = 100.0, 0.0, 100.0, []
            for day, step in zip(days, noise):
                change = (0.45 * change if n == 0 else 0) + float(step)
                price *= 1 + change
                prices = (before, max(before, price) * 1.003, min(before, price) * 0.997, price)
                rows.append(RawBar(day.opens, day.closes, *(D(str(round(x, 2))) for x in prices), D(10**7)))
                before = price
            series = Series(key, Timeframe.D1, "sample", Adjustment.SPLIT)
            incoming = Incoming(series, days[0].opens, days[-1].closes, tuple(rows), ((b"made up", "csv"),))
            await c.history.save(incoming, by=UUID(int=1), accept_reason="made up for a test")
    finally:
        await c.close()

asyncio.run(main())
`;

export function sampleData(): void {
  python(PRICES);
}
