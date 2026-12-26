"""Settings routes. Personal settings need a login; system settings need the owner."""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from quantdesk.core.domain import Permission, Principal, requires
from quantdesk.settings.errors import UnknownSettingError
from quantdesk.settings.models import DEFINITIONS, Scope, definition
from quantdesk.settings.service import SettingsService


class NewValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: StrictBool | StrictStr


class Change(BaseModel):
    changed_by: UUID
    changed_at: datetime
    old_value: bool | str
    new_value: bool | str


def _user(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def _in_scope(key: str, scope: Scope) -> None:
    """Stops a system setting from being changed through the personal route."""
    if definition(key).scope is not scope:
        raise UnknownSettingError(f"There is no {scope} setting with this name.")


def settings_router(service: SettingsService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

    @router.get("")
    @requires(Permission.SIGNED_IN)
    async def read_all(request: Request) -> list[dict[str, Any]]:
        values = await service.all_for(_user(request))
        return [
            {
                "key": item.key,
                "value": values[item.key],
                "scope": item.scope,
                "kind": item.kind,
                "choices": item.choices,
                "description": item.description,
            }
            for item in DEFINITIONS
        ]

    @router.get("/{key}/history")
    @requires(Permission.SIGNED_IN)
    async def history(key: str, request: Request) -> list[Change]:
        changes = await service.history(key, user_id=_user(request))
        return [Change.model_validate(change, from_attributes=True) for change in changes]

    @router.put("/personal/{key}")
    @requires(Permission.SIGNED_IN)
    async def change_personal(key: str, body: NewValue, request: Request) -> dict[str, bool | str]:
        _in_scope(key, Scope.USER)
        return {"value": await service.change(key, body.value, by=_user(request))}

    @router.put("/system/{key}")
    @requires(Permission.MANAGE_SYSTEM)
    async def change_system(key: str, body: NewValue, request: Request) -> dict[str, bool | str]:
        _in_scope(key, Scope.SYSTEM)
        return {"value": await service.change(key, body.value, by=_user(request))}

    return router
