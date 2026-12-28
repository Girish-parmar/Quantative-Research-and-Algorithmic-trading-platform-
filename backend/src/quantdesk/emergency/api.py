"""Routes for emergencies. Pause and cancel need no extra code; closing everything does."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.emergency.models import Contact, Level, Standing
from quantdesk.emergency.runbook import STEPS, reach
from quantdesk.emergency.service import EmergencyService

_Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
type Accounts = Callable[[], Awaitable[list[UUID]]]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StopBody(_Body):
    level: Literal["pause", "cancel"]
    reason: _Reason
    account_id: UUID | None = None
    """Nothing means every account."""


class CloseBody(_Body):
    level: Literal["flatten", "lockout"]
    reason: _Reason
    account_id: UUID | None = None


class NormalBody(_Body):
    account_id: UUID
    reason: _Reason


class ContactBody(_Body):
    phone: Annotated[str, Field(max_length=100)]
    website: Annotated[str, Field(max_length=300)]


class StandingView(BaseModel):
    account_id: UUID
    level: str
    reason: str
    source: str
    at: datetime | None


class EventView(BaseModel):
    at: datetime
    level: str | None
    source: str
    person: UUID | None
    text: str


class RunbookView(BaseModel):
    steps: list[str]
    phone: str
    website: str
    contact: str


def _view(item: Standing) -> StandingView:
    return StandingView(
        account_id=item.account_id,
        level=item.level.name.lower(),
        reason=item.reason,
        source=item.source,
        at=item.at,
    )


def _person(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def emergency_router(emergency: EmergencyService, accounts: Accounts) -> APIRouter:
    router = APIRouter(prefix="/api/v1/emergency", tags=["emergency"])

    async def everywhere(body: StopBody | CloseBody, by: UUID) -> list[StandingView]:
        chosen = await accounts() if body.account_id is None else [body.account_id]
        level = Level[body.level.upper()]
        return [_view(await emergency.raise_to(item, level, body.reason, by=by)) for item in chosen]

    @router.get("")
    @requires(Permission.VIEW)
    async def levels() -> list[StandingView]:
        return [_view(await emergency.standing(item)) for item in await accounts()]

    @router.post("/stop")
    @requires(Permission.TRADE)
    async def stop(body: StopBody, request: Request) -> list[StandingView]:
        return await everywhere(body, _person(request))

    @router.post("/close")
    @requires(Permission.MANAGE_BROKERS)
    async def close(body: CloseBody, request: Request) -> list[StandingView]:
        return await everywhere(body, _person(request))

    @router.post("/normal")
    @requires(Permission.MANAGE_BROKERS)
    async def normal(body: NormalBody, request: Request) -> StandingView:
        return _view(await emergency.back_to_normal(body.account_id, body.reason, by=_person(request)))

    @router.get("/{account_id}/events")
    @requires(Permission.VIEW)
    async def events(account_id: UUID) -> list[EventView]:
        return [
            EventView(
                at=item.at,
                level=None if item.level is None else item.level.name.lower(),
                source=item.source,
                person=item.person,
                text=item.text,
            )
            for item in await emergency.events(account_id)
        ]

    @router.get("/{account_id}/runbook")
    @requires(Permission.VIEW)
    async def runbook(account_id: UUID) -> RunbookView:
        contact = (await emergency.contacts()).get(account_id, Contact())
        return RunbookView(
            steps=list(STEPS), phone=contact.phone, website=contact.website, contact=reach(contact)
        )

    @router.put("/{account_id}/runbook", status_code=204)
    @requires(Permission.MANAGE_BROKERS)
    async def save_runbook(account_id: UUID, body: ContactBody) -> None:
        await emergency.save_contact(account_id, Contact(body.phone, body.website))

    return router
