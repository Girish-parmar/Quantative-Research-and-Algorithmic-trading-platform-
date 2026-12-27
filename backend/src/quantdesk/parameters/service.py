"""Save and read parameter sets."""

from collections.abc import Mapping
from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.models import ParameterSet, Space
from quantdesk.parameters.repository import ParameterRepository


class ParameterService:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._database = database
        self._clock = clock

    async def save(
        self, strategy_version_id: UUID, name: str, space: Space, values: Mapping[str, object], *, by: UUID
    ) -> ParameterSet:
        """Add the next version, or return the newest one if nothing changed."""
        checked = space.check(values)
        async with self._database.transaction() as session:
            repository = ParameterRepository(session)
            await repository.lock(strategy_version_id, name)
            earlier = await repository.versions(strategy_version_id, name)
            if earlier and (earlier[0].space, earlier[0].values) == (space, checked):
                return earlier[0]
            version = earlier[0].version + 1 if earlier else 1
            item = ParameterSet(
                new_id(), strategy_version_id, name, version, space, checked, by, self._clock.now()
            )
            await repository.add(item)
        return item

    async def get(self, set_id: UUID) -> ParameterSet:
        async with self._database.transaction() as session:
            found = await ParameterRepository(session).get(set_id)
        if found is None:
            raise ParameterError("This parameter set does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, strategy_version_id: UUID) -> list[ParameterSet]:
        """The newest version of each set, by name."""
        async with self._database.transaction() as session:
            return await ParameterRepository(session).newest(strategy_version_id)

    async def versions(self, strategy_version_id: UUID, name: str) -> list[ParameterSet]:
        async with self._database.transaction() as session:
            return await ParameterRepository(session).versions(strategy_version_id, name)
