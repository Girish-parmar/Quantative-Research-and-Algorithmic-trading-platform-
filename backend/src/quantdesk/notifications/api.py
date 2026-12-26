"""Alert routes. Everyone sees and accepts only their own alerts."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.notifications.models import Severity
from quantdesk.notifications.service import NotificationService


class AlertView(BaseModel):
    id: UUID
    severity: Severity
    code: str
    title: str
    body: str
    trace_id: str | None
    created_at: datetime
    accepted_at: datetime | None


class TestView(BaseModel):
    channels: dict[str, str | None]
    """Empty text means that the channel accepted the message."""


def _me(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def notifications_router(service: NotificationService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])

    @router.get("")
    @requires(Permission.SIGNED_IN)
    async def inbox(
        request: Request, open_only: bool = False, limit: Annotated[int, Query(ge=1, le=500)] = 100
    ) -> list[AlertView]:
        alerts = await service.inbox(_me(request), open_only=open_only, limit=limit)
        return [AlertView.model_validate(alert, from_attributes=True) for alert in alerts]

    @router.post("/{alert_id}/accept")
    @requires(Permission.SIGNED_IN)
    async def accept(alert_id: UUID, request: Request) -> dict[str, str]:
        await service.accept(alert_id, _me(request))
        return {"status": "accepted"}

    @router.post("/test")
    @requires(Permission.SIGNED_IN)
    async def test(request: Request) -> TestView:
        return TestView(channels=await service.send_test(_me(request)))

    return router
