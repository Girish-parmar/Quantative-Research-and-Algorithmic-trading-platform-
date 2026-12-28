"""List, work out and save indicators."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.ids import new_id
from quantdesk.indicators.builtin import BUILT_IN
from quantdesk.indicators.custom import check_draft, sample_bars, settings_to_try
from quantdesk.indicators.errors import IndicatorNotFoundError
from quantdesk.indicators.models import (
    Bars,
    CustomIndicator,
    CustomKind,
    Draft,
    Indicator,
    IndicatorInfo,
    Values,
)
from quantdesk.indicators.registry import Registry
from quantdesk.indicators.repository import CustomIndicatorRepository
from quantdesk.indicators.sandbox import Sandbox

_BARS_AFTER_WARMUP = 300


class IndicatorService:
    def __init__(self, database: Database, clock: Clock, sandbox: Sandbox) -> None:
        self._database = database
        self._clock = clock
        self._sandbox = sandbox
        self._built_in = Registry(BUILT_IN)

    async def all(self) -> list[IndicatorInfo]:
        """The built-in ones, and the newest version of each custom one."""
        async with self._database.transaction() as session:
            custom = await CustomIndicatorRepository(session).newest()
        built_in = [_built_in_info(self._built_in.get(name)) for name in sorted(self._built_in.names)]
        return built_in + [_custom_info(item) for item in custom]

    async def info(self, name: str, version: str | None = None) -> IndicatorInfo:
        found = await self._find(name, version)
        return _custom_info(found) if isinstance(found, CustomIndicator) else _built_in_info(found)

    async def compute(
        self, name: str, parameters: Mapping[str, object], bars: Bars, *, version: str | None = None
    ) -> Values:
        (values,) = await self.compute_many(name, parameters, [bars], version=version)
        return values

    async def compute_many(
        self,
        name: str,
        parameters: Mapping[str, object],
        series: Sequence[Bars],
        *,
        version: str | None = None,
    ) -> list[Values]:
        found = await self._find(name, version)
        if not isinstance(found, CustomIndicator):
            return [self._built_in.compute(name, parameters, bars) for bars in series]
        draft = found.draft
        jobs = [(draft.space.check(parameters), bars) for bars in series]
        return await self._sandbox.run(draft.kind, draft.text, draft.outputs, draft.warmup_bars, jobs)

    async def save(self, draft: Draft, *, by: UUID) -> IndicatorInfo:
        """Try it on made-up prices, then add the next version. The same text again changes nothing.

        Only the owner may save Python code. The route checks that.
        """
        check_draft(draft, self._built_in.names)
        await self._try_out(draft)
        async with self._database.transaction() as session:
            repository = CustomIndicatorRepository(session)
            await repository.lock(draft.name)
            newest = await repository.find(draft.name)
            if newest is not None and newest.draft == draft:
                return _custom_info(newest)
            version = newest.version + 1 if newest else 1
            item = CustomIndicator(new_id(), version, draft, by, self._clock.now())
            await repository.add(item)
        return _custom_info(item)

    async def _try_out(self, draft: Draft) -> None:
        bars, tries = sample_bars(draft.warmup_bars + _BARS_AFTER_WARMUP), settings_to_try(draft.space)
        if draft.kind is CustomKind.FORMULA:  # it can only see its own bar and the one before
            await self._sandbox.run(
                draft.kind, draft.text, draft.outputs, draft.warmup_bars, [(p, bars) for p in tries]
            )
            return
        await self._sandbox.check(draft.kind, draft.text, draft.outputs, draft.warmup_bars, tries, bars)

    async def _find(self, name: str, version: str | None) -> Indicator | CustomIndicator:
        if name in self._built_in.names:
            built_in = self._built_in.get(name)
            if version in (None, built_in.version):
                return built_in
        elif version is None or version.isdecimal():
            async with self._database.transaction() as session:
                number = None if version is None else int(version)
                custom = await CustomIndicatorRepository(session).find(name, number)
            if custom is not None:
                return custom
        raise IndicatorNotFoundError(
            f"There is no indicator called {name}{f' {version}' if version else ''}."
        )


def _built_in_info(item: Indicator) -> IndicatorInfo:
    return IndicatorInfo(
        item.name, item.version, item.title, item.space, item.outputs, item.warmup_bars, custom=False
    )


def _custom_info(item: CustomIndicator) -> IndicatorInfo:
    draft = item.draft
    return IndicatorInfo(
        draft.name, str(item.version), draft.name, draft.space, draft.outputs, draft.warmup_bars, custom=True
    )
