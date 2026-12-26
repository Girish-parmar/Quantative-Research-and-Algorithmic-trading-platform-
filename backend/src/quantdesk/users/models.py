"""People as the screens show them. Login data stays in the access module."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from quantdesk.access.models import AccountStatus, Role
from quantdesk.users.errors import ProfileError

INVITABLE = frozenset({Role.TRADER, Role.VIEWER})
_MAX_NAME = 50


class Relation(StrEnum):
    """Personal mode: this application is never offered to anyone else."""

    SELF = "self"
    FAMILY = "family"


@dataclass(frozen=True, slots=True)
class Person:
    user_id: UUID
    name: str
    display_name: str
    role: Role
    status: AccountStatus

    @property
    def relation(self) -> Relation:
        return Relation.SELF if self.role is Role.OWNER else Relation.FAMILY


def check_display_name(name: str) -> str:
    """Any language is fine. Hidden characters are not, because they can disguise a name."""
    name = name.strip()
    if not name or len(name) > _MAX_NAME or not name.isprintable():
        raise ProfileError(f"The name must have 1 to {_MAX_NAME} visible characters.")
    return name
