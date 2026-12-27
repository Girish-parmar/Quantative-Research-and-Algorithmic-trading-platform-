"""Checks that stop bad data before it is stored for use. Nothing is ever corrected here."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from itertools import groupby, pairwise
from zoneinfo import ZoneInfo

from quantdesk.core.domain import Timeframe, TradingCalendar
from quantdesk.history.models import Finding, RawBar, Severity
from quantdesk.instruments.models import Kind

_NEW_YORK = ZoneInfo("America/New_York")
DECIMALS = 6
"""The store keeps this many decimals. More would be cut off, so they are refused."""

# These four limits are my choice. They mark data for a person to look at.
_JUMP = Decimal("0.30")
_SPIKE = Decimal("0.20")
_RETURNS = Decimal("0.05")
_FROZEN_BARS = 20


class _Findings:
    def __init__(self) -> None:
        self._places: dict[tuple[str, Severity], list[datetime]] = {}
        self._texts: dict[str, str] = {}

    def add(self, check: str, severity: Severity, places: Sequence[datetime], text: str) -> None:
        if places:
            self._places.setdefault((check, severity), []).extend(places)
            self._texts[check] = text

    def result(self) -> list[Finding]:
        found = []
        for (check, severity), places in self._places.items():
            first = min(places)
            at = first.astimezone(_NEW_YORK)
            detail = f"{self._texts[check]} First at {at:%Y-%m-%d %H:%M} in New York."
            found.append(Finding(check, severity, len(places), first, detail))
        return found


def _prices(bar: RawBar) -> tuple[Decimal, ...]:
    return bar.open, bar.high, bar.low, bar.close


def _is_number(bar: RawBar) -> bool:
    return all(value.is_finite() for value in (*_prices(bar), bar.volume))


def _too_exact(bar: RawBar) -> bool:
    return any(value != round(value, DECIMALS) for value in (*_prices(bar), bar.volume))


def check_bars(
    bars: Sequence[RawBar],
    timeframe: Timeframe,
    kind: Kind,
    start: datetime,
    end: datetime,
    calendar: TradingCalendar,
    now: datetime,
) -> list[Finding]:
    found = _Findings()
    expected = {
        bar_start: bar_end
        for session in calendar.sessions(start, end)
        for bar_start, bar_end in session.bar_times(timeframe)
        if bar_start < end
    }
    _check_times(found, bars, expected, now)
    numbers = [bar for bar in bars if _is_number(bar)]
    found.add(
        "not_a_number",
        Severity.ERROR,
        [b.start for b in bars if not _is_number(b)],
        "A value is not a number.",
    )
    _check_values(found, numbers, kind)
    if kind is not Kind.OPTION:  # option prices really do jump and stand still
        _check_moves(found, numbers)
    return found.result()


def _check_times(
    found: _Findings, bars: Sequence[RawBar], expected: dict[datetime, datetime], now: datetime
) -> None:
    pairs = list(pairwise(bars))
    error = Severity.ERROR
    found.add("duplicate", error, [b.start for a, b in pairs if a.start == b.start], "A bar appears twice.")
    found.add("order", error, [b.start for a, b in pairs if a.start > b.start], "Bars are not in time order.")
    wrong = [bar.start for bar in bars if expected.get(bar.start) != bar.end]
    found.add("time", error, wrong, "A bar is outside trading hours or the period. Check the time zone.")
    found.add("future", error, [b.start for b in bars if b.end > now], "A bar has not ended yet.")
    present = {bar.start for bar in bars}
    missing = [start for start, end in expected.items() if start not in present and end <= now]
    found.add("missing", Severity.NOTICE, missing, "The source has no bar for these times.")


def _check_values(found: _Findings, bars: Sequence[RawBar], kind: Kind) -> None:
    def where(wrong: list[bool]) -> list[datetime]:
        return [bar.start for bar, is_wrong in zip(bars, wrong, strict=True) if is_wrong]

    error = Severity.ERROR
    impossible = [bar.high != max(_prices(bar)) or bar.low != min(_prices(bar)) for bar in bars]
    found.add(
        "impossible", error, where(impossible), "The high is not the highest or the low not the lowest."
    )
    if kind is not Kind.FUTURE:  # some futures have traded below zero
        found.add(
            "not_positive", error, where([min(_prices(b)) <= 0 for b in bars]), "A price is not above zero."
        )
    found.add("volume", error, where([bar.volume < 0 for bar in bars]), "The volume is below zero.")
    text = f"A value has more than {DECIMALS} decimals."
    found.add("precision", error, where([_too_exact(bar) for bar in bars]), text)
    moved = [bar.volume == 0 and bar.high != bar.low for bar in bars]
    found.add("no_volume", Severity.SUSPICIOUS, where(moved), "The price moved without any trade.")


def _check_moves(found: _Findings, bars: Sequence[RawBar]) -> None:
    usable = [bar for bar in bars if min(_prices(bar)) > 0]
    closes = [bar.close for bar in usable]
    spikes, jumps = [], []
    for index in range(1, len(usable)):
        move = closes[index] / closes[index - 1] - 1
        after = closes[index + 1] if index + 1 < len(usable) else None
        back = after is not None and abs(after / closes[index - 1] - 1) < _RETURNS
        if abs(move) > _SPIKE and back:
            spikes.append(usable[index].start)
        elif abs(move) > _JUMP and abs(closes[index - 1] / closes[max(index - 2, 0)] - 1) <= _SPIKE:
            jumps.append(usable[index].start)
    for bar in usable:
        if (
            bar.high / max(bar.open, bar.close) - 1 > _SPIKE
            or 1 - bar.low / min(bar.open, bar.close) > _SPIKE
        ):
            spikes.append(bar.start)
    found.add("spike", Severity.SUSPICIOUS, spikes, "The price jumped and came straight back.")
    found.add(
        "jump", Severity.SUSPICIOUS, jumps, "The price changed level. It may be a split or a wrong price."
    )
    frozen = []
    for _, group in groupby(usable, key=_prices):
        same = list(group)
        if len(same) >= _FROZEN_BARS:
            frozen.append(same[0].start)
    found.add(
        "frozen", Severity.SUSPICIOUS, frozen, f"The price stood still for {_FROZEN_BARS} bars or more."
    )
