"""Roles, permissions and accounts."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from quantdesk.access.errors import ConfirmNeededError, LoginNeededError
from quantdesk.core.domain import Permission, Principal
from quantdesk.core.errors import AccessError


class Role(StrEnum):
    OWNER = "owner"
    TRADER = "trader"
    VIEWER = "viewer"


class AccountStatus(StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    DISABLED = "disabled"


_VIEWER = frozenset({Permission.PUBLIC, Permission.SIGNED_IN, Permission.VIEW})
ROLE_PERMISSIONS = {
    Role.VIEWER: _VIEWER,
    Role.TRADER: _VIEWER | {Permission.TRADE, Permission.RESEARCH},
    Role.OWNER: frozenset(Permission),
}
CONFIRMED_ONLY = frozenset(
    {
        Permission.CHANGE_LIMITS,
        Permission.MANAGE_BROKERS,
        Permission.MANAGE_USERS,
        Permission.MANAGE_SYSTEM,
    }
)
"""These need a one-time code that was entered recently, not only a login."""


@dataclass(frozen=True, slots=True)
class Account:
    user_id: UUID
    name: str
    role: Role
    status: AccountStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Invitation:
    """The token is shown once and stored only as a hash."""

    user_id: UUID
    token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class AuditEvent:
    at: datetime
    user_id: UUID | None
    action: str
    outcome: str
    trace_id: str | None
    address: str | None


def check_permission(
    principal: Principal | None, permission: Permission | None, now: datetime, confirm_window: timedelta
) -> None:
    """Raise an error unless this person may do this now."""
    if permission is None:
        raise AccessError("This address is closed.")
    if permission is Permission.PUBLIC:
        return
    if principal is None:
        raise LoginNeededError("You are not signed in, or your session has ended.", action="Sign in.")
    if permission not in principal.permissions:
        raise AccessError("Your role does not allow this.", action="Ask the owner.")
    if permission in CONFIRMED_ONLY and now - principal.confirmed_at > confirm_window:
        raise ConfirmNeededError(
            "This change needs a new one-time code.", action="Enter the code from your phone."
        )
