"""Turns each measure into one common signal, and joins several of them.

Every signal is for research only. It can reach a strategy only after the validation gates (T074),
and nothing in this module can change that.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from itertools import combinations
from uuid import UUID

import numpy as np

from quantdesk.options_analytics.errors import AnalyticsError
from quantdesk.volatility.models import Measure, Quality

_FEWEST_DAYS = 20


@dataclass(frozen=True, slots=True)
class CommonSignal:
    name: str
    instrument_id: UUID
    value: float
    """-1 to 1. 0 is no view."""
    known_at: datetime
    data_day: date | None
    source: str

    @property
    def research_only(self) -> bool:
        return True


class Direction(StrEnum):
    """How to read a high put-call ratio. Each way is a separate trial."""

    FOLLOW = "follow"
    FADE = "fade"


def to_signal(instrument_id: UUID, measure: Measure) -> CommonSignal:
    if measure.signal is None or measure.available_at is None:
        raise AnalyticsError(f"{measure.name} has no signal: {measure.reason or 'no value'}.")
    return CommonSignal(
        measure.name, instrument_id, measure.signal, measure.available_at, measure.data_day, measure.source
    )


def ratio_signal(percentile: float, direction: Direction) -> float:
    """Many puts are a sign of falling prices for "follow", and of rising prices for "fade"."""
    strength = 2 * percentile - 1
    return -strength if direction is Direction.FOLLOW else strength


def combine(measures: Sequence[Measure]) -> Measure:
    """The plain average of the signals that exist. Fitted weights must be learned inside a test period."""
    if not measures:
        raise AnalyticsError("There is nothing to combine.")
    as_of = max(measure.as_of for measure in measures)
    known = [measure for measure in measures if measure.signal is not None]
    left_out = "; ".join(f"{m.name}: {m.reason}" for m in measures if m.signal is None)
    if not known:
        return Measure.missing("combined", as_of, left_out)
    value = sum(measure.signal or 0 for measure in known) / len(known)
    late = any(measure.delayed for measure in known)
    return Measure(
        "combined",
        value,
        value,
        as_of,
        max((m.available_at for m in known if m.available_at), default=None),
        ", ".join(sorted({measure.source for measure in known})),
        len(known),
        Quality.LATE if late else Quality.GOOD,
        min((m.data_day for m in known if m.data_day), default=None),
        reason=left_out,
    )


def overlap(histories: Mapping[str, Mapping[date, float]]) -> dict[tuple[str, str], float | None]:
    """How closely each pair moves together, from -1 to 1. None if there are too few common days."""
    found: dict[tuple[str, str], float | None] = {}
    for one, two in combinations(sorted(histories), 2):
        days = sorted(histories[one].keys() & histories[two].keys())
        a, b = (np.array([histories[name][day] for day in days]) for name in (one, two))
        usable = len(days) >= _FEWEST_DAYS and np.ptp(a) > 0 and np.ptp(b) > 0
        found[one, two] = float(np.corrcoef(a, b)[0, 1]) if usable else None
    return found
