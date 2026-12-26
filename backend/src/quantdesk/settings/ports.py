"""What other modules may use."""

from typing import Protocol
from uuid import UUID

from quantdesk.settings.models import SettingValue


class SettingsReader(Protocol):
    async def get(self, key: str, user_id: UUID | None = None) -> SettingValue: ...
