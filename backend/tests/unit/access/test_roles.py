from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from quantdesk.access.models import CONFIRMED_ONLY, ROLE_PERMISSIONS, Role, check_permission
from quantdesk.core.domain import Permission, Principal
from quantdesk.core.errors import AccessError

NOW = datetime(2025, 1, 2, tzinfo=UTC)
WINDOW = timedelta(minutes=10)
P = Permission


def person(role: Role) -> Principal:
    return Principal(uuid4(), uuid4(), "x", role, ROLE_PERMISSIONS[role], NOW)


def allowed(principal: Principal | None, permission: Permission | None) -> str:
    try:
        check_permission(principal, permission, NOW, WINDOW)
    except AccessError as error:
        return error.code
    return "ok"


def test_the_whole_permission_table() -> None:
    viewer = {P.PUBLIC, P.SIGNED_IN, P.VIEW}
    trader = viewer | {P.TRADE, P.RESEARCH}
    for permission in Permission:
        assert (allowed(person(Role.VIEWER), permission) == "ok") == (permission in viewer)
        assert (allowed(person(Role.TRADER), permission) == "ok") == (permission in trader)
        assert allowed(person(Role.OWNER), permission) == "ok"
        assert allowed(None, permission) == ("ok" if permission is P.PUBLIC else "LOGIN_EXPIRED")


def test_a_route_without_a_permission_is_refused_for_everyone() -> None:
    for principal in (None, person(Role.OWNER)):
        assert allowed(principal, None) == "ACCESS_DENIED"


@pytest.mark.parametrize("permission", sorted(CONFIRMED_ONLY))
def test_sensitive_changes_need_a_recent_code(permission: Permission) -> None:
    owner = replace(person(Role.OWNER), confirmed_at=NOW - WINDOW)
    assert allowed(owner, permission) == "ok"
    owner = replace(owner, confirmed_at=NOW - WINDOW - timedelta(seconds=1))
    assert allowed(owner, permission) == "ACCESS_CONFIRM_NEEDED"


def test_limits_brokers_people_and_system_are_sensitive() -> None:
    assert {P.CHANGE_LIMITS, P.MANAGE_BROKERS, P.MANAGE_USERS, P.MANAGE_SYSTEM} == CONFIRMED_ONLY
