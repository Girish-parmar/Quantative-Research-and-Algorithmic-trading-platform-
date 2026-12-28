"""Build-up and true build-up (sections 1 and 2 of the analytics specification).

More open interest does not show who began the trades. The price change is that of the underlying,
so a signal is always a view on the underlying, for calls and for puts.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import median

from quantdesk.options_analytics.models import BuildUp, Choices, Position

_TOLERANCE = 1e-9

_TABLE = {
    (True, True): (BuildUp.LONG_BUILD_UP, 1.0),
    (False, True): (BuildUp.SHORT_BUILD_UP, -1.0),
    (True, False): (BuildUp.SHORT_COVERING, 0.5),
    (False, False): (BuildUp.LONG_UNWINDING, -0.5),
}


def classify(
    price_change: float, interest_change: float, daily_volatility: float, choices: Choices
) -> tuple[BuildUp, float]:
    small_price = abs(price_change) < choices.price_share * daily_volatility - _TOLERANCE
    small_interest = abs(interest_change) < choices.interest_change - _TOLERANCE
    if small_price or small_interest or not price_change:
        return BuildUp.NONE, 0.0
    return _TABLE[price_change > 0, interest_change > 0]


@dataclass(frozen=True, slots=True)
class BuildUpInput:
    positions: tuple[Position, ...]
    price_change: float | None
    daily_volatility: float | None
    """A normal day's move over the 20 days before, as a share of the price."""
    past_volumes: tuple[float, ...]
    """Of this side, for the days before, the newest last."""
    expected_expiries: frozenset[date]
    problems: tuple[str, ...]
    """Why this day cannot be compared with the day before, such as a split."""


@dataclass(frozen=True, slots=True)
class BuildUpResult:
    reading: BuildUp
    signal: float | None
    score: float
    interest_change: float | None
    risk_change: float | None
    checks: Mapping[str, bool]
    reason: str = ""


def true_build_up(day: BuildUpInput, choices: Choices) -> BuildUpResult:
    known = [p for p in day.positions if p.before is not None and p.now is not None]
    interest = _change(sum(p.before or 0 for p in known), sum(p.now or 0 for p in known))
    if interest is None or day.price_change is None or not day.daily_volatility:
        reason = "open interest is missing" if interest is None else "a daily price is missing"
        return BuildUpResult(BuildUp.NONE, None, 0, interest, None, {}, reason)
    reading, signal = classify(day.price_change, interest, day.daily_volatility, choices)
    weighted = [p for p in known if p.delta_before is not None]
    risk = _change(sum(_risk(p, p.before) for p in weighted), sum(_risk(p, p.now) for p in weighted))
    gaps = _gaps(day, known, choices)
    problems = [*day.problems, *gaps, *_bad_quotes(known, choices)]
    checks = {
        "all_expiries": not gaps,
        "volume": _enough_volume(day, choices),
        "risk_weighted": risk is not None and _agrees(interest, risk, choices),
        "clean_day": not problems,
    }
    passed = sum(checks.values())
    if not checks["clean_day"]:
        return BuildUpResult(reading, None, passed / 4, interest, risk, checks, "; ".join(problems))
    if reading is BuildUp.NONE:
        return BuildUpResult(reading, 0.0, passed / 4, interest, risk, checks)
    if passed < choices.fewest_checks:
        reason = f"only {passed} of 4 checks passed"
        return BuildUpResult(reading, None, passed / 4, interest, risk, checks, reason)
    return BuildUpResult(reading, signal * passed / 4, passed / 4, interest, risk, checks)


def _change(before: float, now: float) -> float | None:
    return now / before - 1 if before > 0 else None


def _risk(position: Position, interest: int | None) -> float:
    """Always with the delta of the day before. Then a price move alone changes nothing."""
    return abs(position.delta_before or 0) * (interest or 0) * float(position.multiplier)


def _agrees(interest: float, risk: float, choices: Choices) -> bool:
    return abs(risk) >= choices.interest_change - _TOLERANCE and (risk > 0) == (interest > 0)


def _gaps(day: BuildUpInput, known: Sequence[Position], choices: Choices) -> list[str]:
    found = [
        f"nothing is known about the expiry {e}"
        for e in sorted(day.expected_expiries - {p.expiry for p in known})
    ]
    lost = sum((p.before or p.now or 0) for p in day.positions if p.before is None or p.now is None)
    total = lost + sum(p.before or 0 for p in known)
    if lost > choices.unknown_share * total:
        found.append("open interest is missing for many contracts")
    return found


def _bad_quotes(known: Sequence[Position], choices: Choices) -> list[str]:
    total = sum(p.before or 0 for p in known)
    without = sum(p.before or 0 for p in known if p.delta_before is None)
    return (
        ["many contracts had no good quote the day before"] if without > choices.unknown_share * total else []
    )


def _enough_volume(day: BuildUpInput, choices: Choices) -> bool:
    today = [p.volume for p in day.positions]
    past = day.past_volumes[-choices.volume_days :]
    if len(past) < choices.volume_days or any(volume is None for volume in today):
        return False
    return sum(volume or 0 for volume in today) >= median(past)
