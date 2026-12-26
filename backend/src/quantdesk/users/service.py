"""Invite, list and change people. The access module keeps the logins."""

from uuid import UUID

from quantdesk.access.models import Invitation, Role
from quantdesk.access.ports import AccountManager
from quantdesk.core.database import Database
from quantdesk.core.errors import ErrorCode
from quantdesk.users.errors import ProfileError
from quantdesk.users.models import INVITABLE, Person, check_display_name
from quantdesk.users.repository import ProfileRepository


class UserService:
    def __init__(self, database: Database, accounts: AccountManager, max_people: int) -> None:
        self._database = database
        self._accounts = accounts
        self._max_people = max_people

    async def people(self) -> list[Person]:
        async with self._database.transaction() as session:
            names = await ProfileRepository(session).display_names()
        return [
            Person(a.user_id, a.name, names.get(a.user_id, a.name), a.role, a.status)
            for a in await self._accounts.accounts()
        ]

    async def person(self, user_id: UUID) -> Person:
        for person in await self.people():
            if person.user_id == user_id:
                return person
        raise ProfileError("This person does not exist.", code=ErrorCode.INPUT_NOT_FOUND)

    async def rename(self, user_id: UUID, display_name: str) -> Person:
        display_name = check_display_name(display_name)
        async with self._database.transaction() as session:
            await ProfileRepository(session).save(user_id, display_name)
        return await self.person(user_id)

    async def invite(self, name: str, role: Role) -> Invitation:
        self._check_role(role)
        return await self._accounts.invite(check_display_name(name), role, self._max_people)

    async def change_role(self, user_id: UUID, role: Role) -> None:
        self._check_role(role)
        await self._accounts.change_role(user_id, role)

    async def disable(self, user_id: UUID) -> None:
        await self._accounts.disable(user_id)

    async def reset_login(self, user_id: UUID) -> Invitation:
        """Give a disabled person a new start only if there is still room."""
        in_use = [p for p in await self.people() if p.status != "disabled" and p.user_id != user_id]
        if len(in_use) >= self._max_people:
            raise ProfileError(f"This application is limited to {self._max_people} people.")
        return await self._accounts.reset_login(user_id)

    @staticmethod
    def _check_role(role: Role) -> None:
        if role not in INVITABLE:
            raise ProfileError("There can be only one owner.", action="Choose trader or viewer.")
