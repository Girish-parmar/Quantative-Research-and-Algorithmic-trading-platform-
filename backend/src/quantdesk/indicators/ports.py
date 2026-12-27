"""What other modules may use."""

from collections.abc import Mapping, Sequence
from typing import Protocol

from quantdesk.indicators.models import Bars, IndicatorInfo, Values


class IndicatorReader(Protocol):
    async def info(self, name: str, version: str | None = None) -> IndicatorInfo: ...

    async def compute(
        self, name: str, parameters: Mapping[str, object], bars: Bars, *, version: str | None = None
    ) -> Values: ...

    async def compute_many(
        self,
        name: str,
        parameters: Mapping[str, object],
        series: Sequence[Bars],
        *,
        version: str | None = None,
    ) -> list[Values]:
        """The same indicator for many instruments at once."""
