"""System health, the error log and backups. For the owner."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel

from quantdesk.core.domain import Permission, requires
from quantdesk.notifications.models import Severity
from quantdesk.operations.service import OperationsService

Limit = Annotated[int, Query(ge=1, le=500)]


class ItemView(BaseModel):
    name: str
    ok: bool
    detail: str


class ProcessView(BaseModel):
    name: str
    version: str
    last_beat_at: datetime | None
    running: bool


class HealthView(BaseModel):
    ok: bool
    items: list[ItemView]
    processes: list[ProcessView]
    versions: dict[str, str]


class ErrorView(BaseModel):
    fingerprint: str
    code: str
    place: str
    message: str
    severity: Severity
    count: int
    first_seen: datetime
    last_seen: datetime
    trace_id: str | None


class BackupView(BaseModel):
    id: UUID
    file: str
    size: int
    rows: int
    sha256: str
    created_at: datetime


def operations_router(service: OperationsService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/operations", tags=["operations"])

    @router.get("/health")
    @requires(Permission.MANAGE_SYSTEM)
    async def health() -> HealthView:
        return HealthView.model_validate(await service.report(), from_attributes=True)

    @router.get("/errors")
    @requires(Permission.MANAGE_SYSTEM)
    async def errors(limit: Limit = 100) -> list[ErrorView]:
        return [ErrorView.model_validate(e, from_attributes=True) for e in await service.errors(limit)]

    @router.get("/backups")
    @requires(Permission.MANAGE_SYSTEM)
    async def backups(limit: Limit = 100) -> list[BackupView]:
        return [BackupView.model_validate(b, from_attributes=True) for b in await service.backups(limit)]

    @router.post("/backups")
    @requires(Permission.MANAGE_SYSTEM)
    async def request_backup() -> dict[str, str]:
        await service.request_backup()
        return {"status": "requested"}

    return router
