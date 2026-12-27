"""The highest side unwinds (section 10). In the US this is a signal for the next morning."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from quantdesk.options_analytics.models import Choices, Trigger
from quantdesk.options_analytics.pcr import expected_move

_TOLERANCE = 1e-9

type Side = Mapping[Decimal, int]
"""Open interest for each strike of one expiry."""


@dataclass(frozen=True, slots=True)
class UnwindingInput:
    price_before: float | None
    price_now: float | None
    implied_volatility: float | None
    days_left: int
    """Trading days until the expiry, which counts as one."""
    calls_before: Side
    calls_now: Side
    puts_before: Side
    puts_now: Side
    next_calls_change: int | None
    """Change of the open interest of all calls in the next expiry."""
    next_puts_change: int | None


@dataclass(frozen=True, slots=True)
class UnwindingResult:
    trigger: Trigger
    signal: float | None
    call_strike: Decimal | None = None
    put_strike: Decimal | None = None
    call_change: float | None = None
    put_change: float | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class _Watched:
    """One fixed strike."""

    strike: Decimal
    lost: int
    change: float
    near: bool
    falls: bool

    def rolled(self, next_change: int, choices: Choices) -> bool:
        return self.falls and next_change >= choices.roll_share * self.lost


def watch(day: UnwindingInput, choices: Choices) -> UnwindingResult:
    if day.days_left <= choices.ignored_days:
        return _nothing("the expiry is too close")
    if day.price_before is None or day.price_now is None or day.implied_volatility is None:
        return _nothing("a price or the implied volatility is missing")
    before = Decimal(str(day.price_before))
    above = {strike: count for strike, count in day.calls_before.items() if strike > before and count}
    below = {strike: count for strike, count in day.puts_before.items() if strike < before and count}
    if not above or not below:
        return _nothing("there was no open interest on both sides of the price")
    reach = expected_move(day.price_now, day.implied_volatility, 1)
    call = _watched(above, day.calls_now, day.price_now, reach, choices)
    put = _watched(below, day.puts_now, day.price_now, reach, choices)
    if call is None or put is None:
        return _nothing("nothing is known today about the strike of yesterday")
    trigger, signal, reason = _decide(day, call, put, choices)
    return UnwindingResult(trigger, signal, call.strike, put.strike, call.change, put.change, reason)


def _nothing(reason: str) -> UnwindingResult:
    return UnwindingResult(Trigger.NONE, None, reason=reason)


def _watched(before: Side, now: Side, price: float, reach: float, choices: Choices) -> _Watched | None:
    strike = max(before, key=lambda item: (before[item], -abs(float(item) - price)))
    if strike not in now:
        return None
    change = now[strike] / before[strike] - 1
    return _Watched(
        strike,
        before[strike] - now[strike],
        change,
        near=abs(float(strike) - price) <= reach,
        falls=change <= -choices.unwinding + _TOLERANCE,
    )


def _decide(
    day: UnwindingInput, call: _Watched, put: _Watched, choices: Choices
) -> tuple[Trigger, float | None, str]:
    sides = ((call, day.next_calls_change), (put, day.next_puts_change))
    if any(side.falls and following is None for side, following in sides):
        return Trigger.NONE, None, "the next expiry is unknown, so this can be a roll"
    if any(side.rolled(following or 0, choices) for side, following in sides):
        return Trigger.ROLL, 0.0, ""
    calls, puts = (side.falls and side.near for side, _ in sides)
    move = (day.price_now or 0) - (day.price_before or 0)
    if calls and puts:
        return Trigger.BOTH_SIDES, 0.0, ""
    if calls and move > 0:
        return Trigger.CEILING_WEAKENING, 1.0, ""
    if puts and move < 0:
        return Trigger.FLOOR_WEAKENING, -1.0, ""
    return Trigger.NONE, 0.0, ""
