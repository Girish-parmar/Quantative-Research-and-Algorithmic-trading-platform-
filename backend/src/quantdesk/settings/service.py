"""Read and change settings."""

from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.settings.models import (
    DEFINITIONS,
    Scope,
    SettingChange,
    SettingDefinition,
    SettingValue,
    definition,
)
from quantdesk.settings.repository import SettingsRepository

_SYSTEM_OWNER = "system"


def _owner(item: SettingDefinition, user_id: UUID | None) -> str:
    if item.scope is Scope.SYSTEM:
        return _SYSTEM_OWNER
    if user_id is None:
        raise ValueError(f"{item.key} is personal, so a user is needed")
    return str(user_id)


class SettingsService:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._database = database
        self._clock = clock

    async def get(self, key: str, user_id: UUID | None = None) -> SettingValue:
        item = definition(key)
        async with self._database.transaction() as session:
            values = await SettingsRepository(session).values([_owner(item, user_id)])
        return values.get(key, item.default)

    async def all_for(self, user_id: UUID) -> dict[str, SettingValue]:
        async with self._database.transaction() as session:
            saved = await SettingsRepository(session).values([_SYSTEM_OWNER, str(user_id)])
        return {item.key: saved.get(item.key, item.default) for item in DEFINITIONS}

    async def change(self, key: str, value: object, *, by: UUID) -> SettingValue:
        """Save the value and its history together. An equal value is not a change."""
        item = definition(key)
        new = item.check(value)
        owner = _owner(item, by)
        async with self._database.transaction() as session:
            repository = SettingsRepository(session)
            await repository.lock(owner, key)
            old = (await repository.values([owner])).get(key, item.default)
            if old != new:
                await repository.save(owner, SettingChange(key, by, self._clock.now(), old, new))
        return new

    async def history(self, key: str, *, user_id: UUID, limit: int = 100) -> list[SettingChange]:
        async with self._database.transaction() as session:
            return await SettingsRepository(session).history(_owner(definition(key), user_id), key, limit)
