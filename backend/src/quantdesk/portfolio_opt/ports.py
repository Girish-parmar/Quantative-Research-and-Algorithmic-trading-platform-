"""What a plan needs from others."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.portfolio_opt.models import Material, Plan, Wish


class Returns(Protocol):
    async def load(self, wish: Wish, now: datetime) -> Material: ...


class Plans(Protocol):
    async def find(self, by: UUID, key: str) -> Plan | None: ...
    async def add(self, item: Plan, key: str) -> Plan: ...
    async def get(self, plan_id: UUID) -> Plan | None: ...
    async def newest(self, limit: int) -> list[Plan]: ...
