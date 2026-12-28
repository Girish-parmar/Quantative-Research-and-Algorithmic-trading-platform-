"""Month, weekday, month-end and expiry-week patterns (section 8 of the analytics specification).

A pattern is compared with all other returns of its kind, not with zero. Prices mostly rose over the
years, so a comparison with zero would find a "pattern" almost everywhere.
"""

from bisect import bisect_left
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import StrEnum
from itertools import pairwise
from math import exp, isfinite, lgamma, log, sqrt

import numpy as np

from quantdesk.indicators.models import Array

FEWEST_YEARS = 10
FEWEST_OTHERS = 100
FALSE_SHARE = 0.10
"""At most this share of the patterns found may be chance."""
_AROUND_MONTH_END = 3
_CONFIDENCE = 0.95
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
_EXPIRY = "Expiry week"
_OTHER = ""


class Kind(StrEnum):
    MONTH = "Month"
    WEEKDAY = "Weekday"
    MONTH_END = "Day around month end"
    EXPIRY_WEEK = "Expiry week"


_LABELS: dict[Kind, tuple[str, ...]] = {
    Kind.MONTH: _MONTHS,
    Kind.WEEKDAY: _WEEKDAYS,
    Kind.MONTH_END: ("-3", "-2", "-1", "+1", "+2", "+3"),
    Kind.EXPIRY_WEEK: (_EXPIRY,),
}


@dataclass(frozen=True, slots=True)
class Summary:
    average: float | None
    median: float | None
    win_rate: float | None
    count: int
    low: float | None
    """The average lies between `low` and `high` with 95% confidence."""
    high: float | None


@dataclass(frozen=True, slots=True)
class Pattern:
    kind: Kind
    label: str
    whole: Summary
    first_half: Summary
    second_half: Summary
    chance: float | None
    """How often pure chance gives such a difference. None if there are too few observations."""
    halves_agree: bool
    tested_together: int = 0
    passed: bool = False
    """After the correction for testing many patterns at once."""
    signal: float | None = None
    reason: str = ""


# ---- statistics ----


def student_t(t: float, freedom: float) -> float:
    """The chance of a value at least this far from zero, on either side."""
    return _beta_share(freedom / (freedom + t * t), freedom / 2, 0.5)


def _beta_share(x: float, a: float, b: float) -> float:
    """The regularized incomplete beta function, by its continued fraction (Lentz's method)."""
    if x <= 0 or x >= 1:
        return min(max(x, 0.0), 1.0)
    if x > (a + 1) / (a + b + 2):
        return 1 - _beta_share(1 - x, b, a)
    tiny = 1e-300
    front = exp(lgamma(a + b) - lgamma(a) - lgamma(b) + a * log(x) + b * log(1 - x)) / a
    c, d = 1.0, 1 / ((1 - (a + b) * x / (a + 1)) or tiny)
    result = d
    for m in range(1, 1000):
        before = result
        for part in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1 / ((1 + part * d) or tiny)
            c = (1 + part / c) or tiny
            result *= c * d
        if abs(result - before) <= 1e-15 * abs(result):
            break
    return front * result


def _t_limit(freedom: float) -> float:
    """The value that is passed with a chance of 5%, found by halving."""
    low, high = 0.0, 1000.0
    for _ in range(80):
        middle = (low + high) / 2
        low, high = (middle, high) if student_t(middle, freedom) > 1 - _CONFIDENCE else (low, middle)
    return high


def describe(values: Array) -> Summary:
    count = len(values)
    if not count:
        return Summary(None, None, None, 0, None, None)
    average = float(values.mean())
    reach = _t_limit(count - 1) * float(values.std(ddof=1)) / sqrt(count) if count > 1 else None
    return Summary(
        average,
        float(np.median(values)),
        float(np.mean(values > 0)),
        count,
        None if reach is None else average - reach,
        None if reach is None else average + reach,
    )


def different(one: Array, other: Array) -> float:
    """Welch's test: the chance of this difference in averages if both were really the same."""
    a, b = one.var(ddof=1) / len(one), other.var(ddof=1) / len(other)
    if a + b <= 0:
        return 1.0
    t = float((one.mean() - other.mean()) / sqrt(a + b))
    return student_t(t, float((a + b) ** 2 / (a**2 / (len(one) - 1) + b**2 / (len(other) - 1))))


def discoveries(chances: Sequence[float], share: float) -> list[bool]:
    """Benjamini-Hochberg: which results stay when many are tested at once."""
    count = len(chances)
    good = [p for rank, p in enumerate(sorted(chances), 1) if p <= share * rank / count]
    limit = max(good, default=-1.0)
    return [p <= limit for p in chances]


# ---- which day is what ----


def places(day: date, calendar: Sequence[date]) -> dict[Kind, str]:
    """`calendar` has every trading day of this month, in order."""
    found = {Kind.MONTH: _MONTHS[day.month - 1], Kind.WEEKDAY: _WEEKDAYS[day.weekday()]}
    first = day.replace(day=1)
    start = bisect_left(calendar, first)
    end = bisect_left(calendar, (first + timedelta(days=31)).replace(day=1))
    index = bisect_left(calendar, day)
    if index - start < _AROUND_MONTH_END:
        found[Kind.MONTH_END] = f"+{index - start + 1}"
    elif end - index <= _AROUND_MONTH_END:
        found[Kind.MONTH_END] = f"-{end - index}"
    third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    if _week(day) == _week(third_friday):
        found[Kind.EXPIRY_WEEK] = _EXPIRY
    return found


def _week(day: date) -> tuple[int, int]:
    return day.isocalendar()[:2]


# ---- the patterns ----


@dataclass(frozen=True, slots=True)
class _Returns:
    """The returns of one kind, each with the last day of its period and its label."""

    days: list[date]
    labels: list[str]
    values: Array

    def of(self, label: str) -> np.ndarray[tuple[int], np.dtype[np.bool_]]:
        return np.array([item == label for item in self.labels], dtype=np.bool_)


def find_patterns(
    days: Sequence[date], closes: Mapping[date, float], calendar: Sequence[date], splits: Collection[date]
) -> list[Pattern]:
    """`calendar` holds `days` and goes on past the end of the current month.

    `splits` are days on which the prices jumped for no real reason. They give no return.
    """
    daily = _daily(days, closes, splits)
    monthly: dict[tuple[int, int], list[date]] = {}
    weekly: dict[tuple[int, int], list[date]] = {}
    for day in days:
        monthly.setdefault((day.year, day.month), []).append(day)
        weekly.setdefault(_week(day), []).append(day)
    following = calendar[bisect_left(calendar, days[-1]) + 1]
    monthly.pop((following.year, following.month), None)  # these are not finished yet
    weekly.pop(_week(following), None)
    by_day = [places(day, calendar) for day in days]
    kinds = {
        Kind.MONTH: _periods(list(monthly.values()), Kind.MONTH, daily, closes, calendar),
        Kind.WEEKDAY: _returns(days, [p[Kind.WEEKDAY] for p in by_day], daily),
        Kind.MONTH_END: _returns(days, [p.get(Kind.MONTH_END, _OTHER) for p in by_day], daily),
        Kind.EXPIRY_WEEK: _periods(list(weekly.values()), Kind.EXPIRY_WEEK, daily, closes, calendar),
    }
    middle = days[len(days) // 2]
    return _correct(
        [_pattern(kind, label, kinds[kind], middle) for kind, labels in _LABELS.items() for label in labels]
    )


def _daily(days: Sequence[date], closes: Mapping[date, float], splits: Collection[date]) -> dict[date, float]:
    """A return needs the closes of two trading days in a row."""
    return {
        day: closes[day] / closes[before] - 1
        for before, day in pairwise(days)
        if day in closes and before in closes and day not in splits
    }


def _returns(days: Sequence[date], labels: Sequence[str], daily: Mapping[date, float]) -> _Returns:
    known = [(day, label) for day, label in zip(days, labels, strict=True) if day in daily]
    values = np.array([daily[day] for day, _ in known], dtype=np.float64)
    return _Returns([day for day, _ in known], [label for _, label in known], values)


def _periods(
    groups: Sequence[Sequence[date]],
    kind: Kind,
    daily: Mapping[date, float],
    closes: Mapping[date, float],
    calendar: Sequence[date],
) -> _Returns:
    """Whole months or weeks, from the last close before them. All their daily returns must be known."""
    kept, labels, values = [], [], []
    for before, group in pairwise(groups):
        if all(day in daily for day in group):
            kept.append(group[-1])
            labels.append(places(group[0], calendar).get(kind, _OTHER))
            values.append(closes[group[-1]] / closes[before[-1]] - 1)
    return _Returns(kept, labels, np.array(values, dtype=np.float64))


def _pattern(kind: Kind, label: str, returns: _Returns, middle: date) -> Pattern:
    inside = returns.of(label)
    early = np.array([day < middle for day in returns.days], dtype=np.bool_)
    values = returns.values
    differences = [
        float(values[inside & half].mean() - values[~inside & half].mean())
        if (inside & half).any() and (~inside & half).any()
        else 0.0
        for half in (early, ~early)
    ]
    whole = describe(values[inside])
    fewest = FEWEST_YEARS if kind is Kind.MONTH else FEWEST_OTHERS
    enough = whole.count >= fewest and int((~inside).sum()) >= fewest
    return Pattern(
        kind,
        label,
        whole,
        describe(values[inside & early]),
        describe(values[inside & ~early]),
        different(values[inside], values[~inside]) if enough else None,
        halves_agree=differences[0] * differences[1] > 0,
        reason="" if enough else f"fewer than {fewest} observations",
    )


def _correct(patterns: Sequence[Pattern]) -> list[Pattern]:
    tested = [p for p in patterns if p.chance is not None]
    kept = iter(discoveries([p.chance or 0.0 for p in tested], FALSE_SHARE))
    return [
        replace(p, tested_together=len(tested)) if p.chance is None else _judge(p, len(tested), next(kept))
        for p in patterns
    ]


def _judge(pattern: Pattern, tested: int, passed: bool) -> Pattern:
    """The signal follows the average return: a month that rises less than others is no reason to sell."""
    average = pattern.whole.average or 0.0
    if not passed:
        signal, reason = 0.0, "this can be chance"
    elif not pattern.halves_agree:
        signal, reason = 0.0, "the two halves of the history disagree"
    elif not isfinite(average) or not (pattern.whole.low or 0) * (pattern.whole.high or 0) > 0:
        signal, reason = 0.0, "it differs from other times, but its own average can be zero"
    else:
        signal, reason = (1.0 if average > 0 else -1.0), ""
    return replace(pattern, tested_together=tested, passed=passed, signal=signal, reason=reason)
