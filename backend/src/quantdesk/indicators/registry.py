"""Finds indicators by name, and catches the ones that use the future."""

from collections.abc import Iterable, Mapping, Sequence

import numpy as np

from quantdesk.indicators.errors import IndicatorError, IndicatorNotFoundError, LookAheadError
from quantdesk.indicators.models import Bars, Indicator, Values

_EVERY_LENGTH = 300
"""Shorter samples are cut at every bar. Longer ones at this many places."""


class Registry:
    def __init__(self, indicators: Iterable[Indicator]) -> None:
        self._indicators: dict[str, Indicator] = {}
        for item in indicators:
            if item.name in self._indicators:
                raise IndicatorError(f"Two indicators are called {item.name}.")
            self._indicators[item.name] = item

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._indicators)

    def get(self, name: str) -> Indicator:
        if name not in self._indicators:
            raise IndicatorNotFoundError(f"There is no indicator called {name}.")
        return self._indicators[name]

    def compute(self, name: str, parameters: Mapping[str, object], bars: Bars) -> Values:
        item = self.get(name)
        with np.errstate(divide="ignore", invalid="ignore"):
            return item.compute(bars, item.space.check(parameters))


def cut_lengths(count: int, first: int) -> list[int]:
    """How many bars to keep in each test, from few to many."""
    if count - first <= _EVERY_LENGTH:
        return list(range(first, count))
    return sorted({int(size) for size in np.linspace(first, count - 1, _EVERY_LENGTH)})


def require_no_future(full: Values, cuts: Sequence[Values]) -> None:
    """Values on cut data must equal the full run, bar by bar. Otherwise raise LookAheadError."""
    for cut in cuts:
        for output, values in cut.items():
            same = np.isclose(values, full[output][: len(values)], rtol=1e-9, atol=1e-12, equal_nan=True)
            if not same.all():
                bar = int(np.flatnonzero(~same)[0]) + 1
                raise LookAheadError(
                    f"The value '{output}' at bar {bar} changes when later prices are added.",
                    action="Use only prices up to the same bar.",
                )
