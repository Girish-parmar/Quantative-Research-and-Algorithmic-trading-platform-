"""A fast first look. It is never used to approve a strategy.

It knows no orders, stops, adjustments, costs or limits. It enters and leaves at the open after a signal, and
works only where a signal can change something. The event version must agree with it when costs are zero.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from itertools import accumulate
from uuid import UUID

import numpy as np

from quantdesk.backtest.models import TradeLine
from quantdesk.core.domain import Side

type Line = np.ndarray[tuple[int], np.dtype[np.float64]]
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Prices:
    """One instrument. Every line has one value for each bar of the test, or not a number without one."""

    symbol: str
    opens: tuple[Decimal | None, ...]
    closes: Line
    entry: Line
    """1 if the rule was true at the end of the bar before."""
    exit: Line


@dataclass(frozen=True, slots=True)
class Look:
    lines: tuple[TradeLine, ...]
    equity: Line
    """At the end of each bar."""


def quick(
    starts: Sequence[datetime],
    days: Sequence[date],
    prices: Mapping[UUID, Prices],
    *,
    side: Side,
    cash: Decimal,
    share: Decimal,
    entries_per_day: int,
) -> Look:
    sign = Decimal(1) if side is Side.BUY else Decimal(-1)
    money, count = cash, len(starts)
    held: dict[UUID, tuple[Decimal, Decimal, datetime]] = {}
    changes: dict[UUID, list[tuple[int, Decimal]]] = {key: [(0, _ZERO)] for key in prices}
    paid: list[tuple[int, Decimal]] = [(0, cash)]
    lines: list[tuple[int, TradeLine]] = []
    entered: dict[date, int] = {}
    moments = np.flatnonzero(np.any([(p.entry == 1) | (p.exit == 1) for p in prices.values()], axis=0))
    for place in map(int, moments):
        leaving = [key for key in held if prices[key].exit[place] == 1 and prices[key].opens[place]]
        entering = [
            key
            for key, line in prices.items()
            if key not in held and line.entry[place] == 1 and line.exit[place] != 1 and line.opens[place]
        ]
        worth = sum((q * _price(prices[key], place) for key, (q, _, _) in held.items()), _ZERO)
        base = min(money + worth, cash)
        for key in leaving:
            quantity, cost, since = held.pop(key)
            back = quantity * _price(prices[key], place)
            money += back
            lines.append(
                (
                    place,
                    TradeLine(prices[key].symbol, side, since, starts[place], back - cost, abs(cost), _ZERO),
                )
            )
            changes[key].append((place, _ZERO))
        for key in entering:
            price, day = _price(prices[key], place), days[place]
            size = (base * share / price).to_integral_value(ROUND_FLOOR)
            if not size or entered.get(day, 0) >= entries_per_day:
                continue
            entered[day] = entered.get(day, 0) + 1
            quantity = sign * size
            held[key] = (quantity, quantity * price, starts[place])
            money -= quantity * price
            changes[key].append((place, quantity))
        paid.append((place, money))
    for key, (_, cost, since) in held.items():
        lines.append((count, TradeLine(prices[key].symbol, side, since, None, None, abs(cost), _ZERO)))
    equity = _steps(paid, count)
    for key, line in prices.items():
        equity = equity + _steps(changes[key], count) * _filled(line)
    return Look(tuple(line for _, line in sorted(lines, key=lambda pair: pair[1].opened_at)), equity)


def _price(line: Prices, place: int) -> Decimal:
    """The open. Without a bar, the last close still counts."""
    shown = line.opens[place]
    return shown if shown is not None else Decimal(str(_filled(line)[place]))


def _filled(line: Prices) -> Line:
    """A missing close is the one before it."""
    places = np.where(np.isnan(line.closes), 0, np.arange(len(line.closes)))
    found: Line = np.nan_to_num(line.closes[np.array(list(accumulate(places.tolist(), max)))])
    return found


def _steps(changes: Sequence[tuple[int, Decimal]], count: int) -> Line:
    """The last value holds until the next change."""
    found = np.empty(count, dtype=np.float64)
    for place, value in changes:
        found[place:] = float(value)
    return found
