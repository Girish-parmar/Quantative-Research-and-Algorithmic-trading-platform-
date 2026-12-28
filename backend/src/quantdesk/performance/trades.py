"""Finds the trades in the ledger, and says how good they were and how much that shows.

The result of a trade is the money it brought minus the money it took. So it does not depend on how the cost
of a position is shared, and all trades together always give the profit of the account.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from math import sqrt
from uuid import UUID

import numpy as np

from quantdesk.core.domain import Bar
from quantdesk.performance.metrics import CERTAIN
from quantdesk.performance.models import Evidence, Excursion, Moment, Strength, Trade, TradeStats
from quantdesk.portfolio.models import ZERO, Book, Entry, Holder, Kind, Saved

FEWEST_TRADES = 30
FEWEST_T = 2.0
"""Both must be the same as in config/gates.toml. A test compares them."""
_MONEY = frozenset({Book.HOLDINGS, Book.TRADING_PROFIT, Book.FEES, Book.DIVIDENDS})
_SETTLED = frozenset({Kind.ASSIGNMENT, Kind.EXERCISE, Kind.EXPIRY})


def find_trades(history: Iterable[Saved]) -> list[Trade]:
    """Every trade, open or closed, in the order in which it began."""
    finder = Finder()
    for saved in history:
        finder.take(saved)
    return finder.trades


class Finder:
    """Takes the lines of a ledger one after the other, in their order."""

    def __init__(self) -> None:
        self.trades: list[Trade] = []
        self._of_fill: dict[str, Trade] = {}

    def take(self, saved: Saved) -> None:
        by_holder: dict[Holder, list[Entry]] = defaultdict(list)
        for entry in saved.change.entries:
            if entry.holder is not None:
                by_holder[entry.holder].append(entry)
        kind = saved.change.kind
        if kind is Kind.FILL:
            ((holder, entries),) = by_holder.items()
            self._fill(saved, holder, entries)
        elif kind is Kind.FEE:
            reference = saved.change.details.reference.removeprefix("fee/")
            for holder, entries in by_holder.items():
                known = self._of_fill.get(reference)
                self._share(saved, holder, entries, [known] if known else self._holding(holder))
        elif kind in _SETTLED or kind is Kind.SPLIT:
            self._change(saved, by_holder)
        else:
            for holder, entries in by_holder.items():
                self._share(saved, holder, entries, self._holding(holder))

    def _holding(self, holder: Holder) -> list[Trade]:
        return [
            trade
            for trade in self.trades
            if trade.strategy_version_id == holder.strategy_version_id
            and trade.held.get(holder.instrument_id)
        ]

    def _new(self, saved: Saved, holder: Holder) -> Trade:
        details = saved.change.details
        trade = Trade(saved.id, holder.strategy_version_id, details.entry_id, details.at)
        self.trades.append(trade)
        return trade

    def _fill(self, saved: Saved, holder: Holder, entries: Sequence[Entry]) -> None:
        details, change = saved.change.details, saved.change.quantity or ZERO
        if details.entry_id is not None:
            key = (details.entry_id, holder.strategy_version_id)
            same = [t for t in self.trades if (t.entry_id, t.strategy_version_id) == key]
            targets = [(same[0] if same else self._new(saved, holder), change)]
        else:
            targets = self._without_entry(saved, holder, change)
        self._of_fill[details.reference] = targets[0][0]
        fees = sum((entry.amount for entry in entries if entry.book is Book.FEES), ZERO)
        value = _money(entries) + fees
        left = value
        for place, (trade, quantity) in enumerate(targets):
            part = left if place == len(targets) - 1 else value * quantity / change
            left -= part
            paid = ZERO if place else fees  # the fees stay with the first part
            _add(trade, saved, holder, quantity, part - paid, paid)

    def _without_entry(self, saved: Saved, holder: Holder, change: Decimal) -> list[tuple[Trade, Decimal]]:
        """Bought or sold by hand. It closes the oldest trades first, and what is left begins a new one."""
        found = []
        for trade in self._holding(holder):
            held = trade.held[holder.instrument_id]
            if held * change < 0:
                part = min(abs(held), abs(change)).copy_sign(change)
                found.append((trade, part))
                change -= part
                if not change:
                    return found
        same = [trade for trade in self._holding(holder) if trade.entry_id is None]
        adds = [trade for trade in same if trade.held[holder.instrument_id] * change > 0]
        found.append((adds[-1] if adds else self._new(saved, holder), change))
        return found

    def _share(self, saved: Saved, holder: Holder, entries: Sequence[Entry], trades: list[Trade]) -> None:
        """Among trades that hold the same thing, by quantity."""
        trades = trades or [self._new(saved, holder)]
        quantity = sum((entry.quantity for entry in entries), ZERO)
        money, fees = _money(entries), _of(entries, Book.FEES)
        dividends = -_of(entries, Book.DIVIDENDS)
        sizes = [abs(trade.held.get(holder.instrument_id, ZERO)) for trade in trades]
        total = sum(sizes, ZERO)
        given = [ZERO] * 4
        for place, (trade, size) in enumerate(zip(trades, sizes, strict=True)):
            last = place == len(trades) - 1
            parts = [
                whole - done if last else whole * size / total
                for whole, done in zip((quantity, money, fees, dividends), given, strict=True)
            ]
            given = [done + part for done, part in zip(given, parts, strict=True)]
            _add(trade, saved, holder, *parts)

    def _change(self, saved: Saved, by_holder: Mapping[Holder, Sequence[Entry]]) -> None:
        """One thing becomes another. If several trades are part of it, they become one trade."""
        for strategy in {holder.strategy_version_id for holder in by_holder}:
            mine = {h: e for h, e in by_holder.items() if h.strategy_version_id == strategy}
            touched = [trade for trade in self.trades if any(trade in self._holding(h) for h in mine)]
            first = touched[0] if touched else self._new(saved, next(iter(mine)))
            for other in touched[1:]:
                self._merge(first, other)
            for holder, entries in mine.items():
                quantity = sum((entry.quantity for entry in entries), ZERO)
                _add(first, saved, holder, quantity, _money(entries))

    def _merge(self, first: Trade, other: Trade) -> None:
        for item, quantity in other.held.items():
            first.held[item] = first.held.get(item, ZERO) + quantity
        first.moments = _together(first.moments, other.moments)
        first.money += other.money
        first.fees += other.fees
        first.dividends += other.dividends
        first.instruments |= other.instruments
        first.closed_at = None
        self.trades.remove(other)
        for reference, trade in self._of_fill.items():
            if trade is other:
                self._of_fill[reference] = first


def _of(entries: Iterable[Entry], book: Book) -> Decimal:
    return sum((entry.amount for entry in entries if entry.book is book), ZERO)


def _money(entries: Iterable[Entry]) -> Decimal:
    """What came in (above zero) or went out. For a future it is what it would have cost."""
    return -sum((entry.amount for entry in entries if entry.book in _MONEY), ZERO)


def _add(
    trade: Trade,
    saved: Saved,
    holder: Holder,
    quantity: Decimal,
    money: Decimal,
    fees: Decimal = ZERO,
    dividends: Decimal = ZERO,
) -> None:
    item, at = holder.instrument_id, saved.change.details.at
    if trade.moments:
        at = max(at, trade.moments[-1].at)  # a fee can be known long after its fill
    left = trade.held.get(item, ZERO) + quantity
    if left:
        trade.held[item] = left
    else:
        trade.held.pop(item, None)
    trade.instruments.add(item)
    trade.money += money
    trade.fees += fees
    trade.dividends += dividends
    trade.last_number = saved.number
    if trade.held:
        trade.closed_at = None
    elif quantity or trade.closed_at is None:
        trade.closed_at = at
    trade.moments.append(Moment(at, dict(trade.held), trade.money))


def _together(first: Sequence[Moment], second: Sequence[Moment]) -> list[Moment]:
    """The states of two trades as if they had always been one."""
    nothing = Moment(first[0].at, {}, ZERO)
    now, found = [nothing, nothing], []
    for moment, which in sorted(
        [(item, 0) for item in first] + [(item, 1) for item in second], key=lambda pair: pair[0].at
    ):
        now[which] = moment
        held: dict[UUID, Decimal] = defaultdict(Decimal)
        for state in now:
            for item, quantity in state.held.items():
                held[item] += quantity
        found.append(Moment(moment.at, {i: q for i, q in held.items() if q}, now[0].money + now[1].money))
    return found


# ---- best and worst while it was open ----


def excursion(
    trade: Trade, bars: Mapping[UUID, Sequence[Bar]], multipliers: Mapping[UUID, Decimal]
) -> Excursion | None:
    """With one instrument the highs and lows count. With several only closing prices do, because their
    highs were not at the same moment. A bar during which something changed is used only for its close.
    """
    at_end: dict[datetime, dict[UUID, Bar]] = defaultdict(dict)
    for item, line in bars.items():
        for bar in line:
            at_end[bar.end][item] = bar
    results: list[Decimal] = []
    moments = trade.moments
    place = used = 0
    for end in sorted(at_end):
        if end < trade.opened_at:
            continue
        while place + 1 < len(moments) and moments[place + 1].at <= end:
            place += 1
        state, known = moments[place], at_end[end]
        if not state.held or any(item not in known for item in state.held):
            continue
        prices = [{item: known[item].close for item in state.held}]
        if len(state.held) == 1 and all(known[item].start >= state.at for item in state.held):
            prices += [{i: known[i].high for i in state.held}, {i: known[i].low for i in state.held}]
        used += 1
        results += [
            state.money + sum((q * multipliers[i] * price[i] for i, q in state.held.items()), ZERO)
            for price in prices
        ]
    if not results:
        return None
    if trade.closed_at:
        results.append(trade.money)
    return Excursion(max(results), min(results), used)


# ---- numbers over many trades ----


def likely_range(wins: int, count: int) -> tuple[float, float]:
    """The Wilson range for a share of wins (95%). It stays between 0 and 1 also for few trades."""
    share, square = wins / count, CERTAIN**2
    middle = (share + square / (2 * count)) / (1 + square / count)
    around = CERTAIN * sqrt(share * (1 - share) / count + square / (4 * count**2)) / (1 + square / count)
    return max(0.0, middle - around), min(1.0, middle + around)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return sum(values, ZERO) / len(values) if values else None


def _evidence(count: int, t_statistic: float | None) -> Evidence:
    if not count:
        return Evidence(Strength.NONE, ("There are no closed trades yet.",))
    reasons = []
    if count < FEWEST_TRADES:
        reasons.append(f"Only {count} closed trades. At least {FEWEST_TRADES} are needed.")
    if t_statistic is None or t_statistic < FEWEST_T:
        reasons.append("The average result can be chance.")
    return Evidence(Strength.WEAK if reasons else Strength.ENOUGH_FOR_TESTS, tuple(reasons))


def _streak(results: Iterable[Decimal]) -> int:
    longest = now = 0
    for result in results:
        now = now + 1 if result < 0 else 0
        longest = max(longest, now)
    return longest


def summarise(trades: Sequence[Trade]) -> TradeStats:
    closed = sorted((t for t in trades if t.closed_at), key=lambda t: t.closed_at or t.opened_at)
    results = [trade.money for trade in closed]
    wins, losses = [r for r in results if r > 0], [r for r in results if r < 0]
    count, average = len(results), _mean(results)
    around = t_statistic = None
    if count > 1 and average is not None:
        error = float(np.std([float(r) for r in results], ddof=1)) / sqrt(count)
        around = (float(average) - CERTAIN * error, float(average) + CERTAIN * error)
        t_statistic = float(average) / error if error > 0 else None
    times = [trade.closed_at - trade.opened_at for trade in closed if trade.closed_at]
    return TradeStats(
        trades=count,
        open_trades=len(trades) - count,
        wins=len(wins),
        losses=len(losses),
        win_rate=len(wins) / count if count else None,
        win_rate_range=likely_range(len(wins), count) if count else None,
        average_win=_mean(wins),
        average_loss=_mean(losses),
        expectancy=average,
        expectancy_range=around,
        t_statistic=t_statistic,
        profit_factor=float(sum(wins) / -sum(losses)) if losses else None,
        largest_win=max(wins, default=None),
        largest_loss=min(losses, default=None),
        longest_losing_streak=_streak(results),
        average_time=sum(times, timedelta()) / count if count else None,
        result=sum(results, ZERO),
        fees=sum((trade.fees for trade in closed), ZERO),
        evidence=_evidence(count, t_statistic),
    )
