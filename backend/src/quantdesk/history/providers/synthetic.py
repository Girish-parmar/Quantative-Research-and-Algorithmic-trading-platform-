"""Made-up prices with known answers. They are the same on every run and never look like advice."""

import random
from collections.abc import Sequence
from decimal import Decimal

from quantdesk.core.domain import Session, Timeframe
from quantdesk.history.models import RawBar

_CENT = Decimal("0.01")
_STEPS = 1000


def synthetic_bars(
    sessions: Sequence[Session],
    timeframe: Timeframe,
    *,
    seed: int,
    first_price: Decimal,
    daily_change: Decimal = Decimal(0),
    noise: Decimal = Decimal("0.01"),
) -> list[RawBar]:
    """Without noise, each day ends `daily_change` above the day before. `noise` is about one day's move."""
    source = random.Random(seed)  # noqa: S311 - repeatable on purpose
    bars, level, price = [], first_price, first_price
    for session in sessions:
        times = session.bar_times(timeframe)
        share = noise / Decimal(len(times)).sqrt()
        for number, (start, end) in enumerate(times, 1):
            opens = price
            level *= 1 + share * source.randint(-_STEPS, _STEPS) / _STEPS
            price = level * (1 + daily_change * number / len(times))
            top = max(opens, price) * (1 + share * source.randint(0, _STEPS) / _STEPS / 4)
            bottom = min(opens, price) * (1 - share * source.randint(0, _STEPS) / _STEPS / 4)
            volume = Decimal(source.randint(1000, 9000))
            first, high, low, last = (value.quantize(_CENT) for value in (opens, top, bottom, price))
            bars.append(RawBar(start, end, first, high, low, last, volume))
        level = price
    return bars
