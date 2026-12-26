"""People routes. Everyone sees their own profile; only the owner manages people."""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from quantdesk.access.models import AccountStatus, Invitation, Role
from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.users.models import Person, Relation
from quantdesk.users.service import UserService

Name = Annotated[str, StringConstraints(max_length=200)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InviteBody(_Body):
    name: Name
    role: Role


class RoleBody(_Body):
    role: Role


class ProfileBody(_Body):
    display_name: Name


class PersonView(BaseModel):
    user_id: UUID
    name: str
    display_name: str
    role: Role
    status: AccountStatus
    relation: Relation


class InvitationView(BaseModel):
    """The only time the token is shown."""

    user_id: UUID
    token: str
    expires_at: datetime


def _view(person: Person) -> PersonView:
    return PersonView.model_validate(person, from_attributes=True)


def _invitation(invitation: Invitation) -> InvitationView:
    return InvitationView.model_validate(invitation, from_attributes=True)


def _me(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def users_router(service: UserService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/users", tags=["users"])

    @router.get("")
    @requires(Permission.MANAGE_USERS)
    async def people() -> list[PersonView]:
        return [_view(person) for person in await service.people()]

    @router.post("")
    @requires(Permission.MANAGE_USERS)
    async def invite(body: InviteBody) -> InvitationView:
        return _invitation(await service.invite(body.name, body.role))

    @router.get("/me")
    @requires(Permission.SIGNED_IN)
    async def me(request: Request) -> PersonView:
        return _view(await service.person(_me(request)))

    @router.put("/me")
    @requires(Permission.SIGNED_IN)
    async def rename(body: ProfileBody, request: Request) -> PersonView:
        return _view(await service.rename(_me(request), body.display_name))

    @router.put("/{user_id}/role")
    @requires(Permission.MANAGE_USERS)
    async def change_role(user_id: UUID, body: RoleBody) -> dict[str, str]:
        await service.change_role(user_id, body.role)
        return {"status": "changed"}

    @router.post("/{user_id}/disable")
    @requires(Permission.MANAGE_USERS)
    async def disable(user_id: UUID) -> dict[str, str]:
        await service.disable(user_id)
        return {"status": "disabled"}

    @router.post("/{user_id}/reset-login")
    @requires(Permission.MANAGE_USERS)
    async def reset_login(user_id: UUID) -> InvitationView:
        return _invitation(await service.reset_login(user_id))

    return router
