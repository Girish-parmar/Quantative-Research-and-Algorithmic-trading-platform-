"""Login, sessions, invitations and stored secrets."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from quantdesk.access.crypto import SecretBox, matching_step, new_code_secret, new_token, token_hash
from quantdesk.access.errors import LoginFailedError, PersonRuleError, SecretUnreadableError
from quantdesk.access.models import (
    ROLE_PERMISSIONS,
    Account,
    AccountStatus,
    Invitation,
    Role,
    check_permission,
)
from quantdesk.access.repository import AccessRepository, SessionRow, StoredSecretRow, UserRow, is_owner
from quantdesk.core.clock import Clock
from quantdesk.core.config import SecuritySettings
from quantdesk.core.database import Database
from quantdesk.core.domain import Permission, Principal
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.core.logging import register_secret

_MAX_TRIES = 5
_LOCK = timedelta(minutes=15)
_INVITATION_LIFE = timedelta(hours=24)
_SEEN_EVERY = timedelta(minutes=1)


class Passwords:
    """Argon2id with the library's current defaults. Slow on purpose, so it runs in a thread."""

    def __init__(self) -> None:
        self._hasher = PasswordHasher()
        self._nobody = self._hasher.hash(new_token())

    async def hash(self, password: str) -> str:
        return await asyncio.to_thread(self._hasher.hash, password)

    async def matches(self, saved: str | None, password: str) -> bool:
        """An unknown name takes the same time as a wrong password."""
        return await asyncio.to_thread(self._check, saved or self._nobody, password) and saved is not None

    def _check(self, saved: str, password: str) -> bool:
        try:
            return self._hasher.verify(saved, password)
        except VerifyMismatchError:
            return False


def _code_purpose(user_id: UUID) -> str:
    return f"code:{user_id}"


class AccessService:
    def __init__(self, database: Database, clock: Clock, box: SecretBox, policy: SecuritySettings) -> None:
        self._database = database
        self._clock = clock
        self._box = box
        self._policy = policy
        self._passwords = Passwords()

    @asynccontextmanager
    async def _repository(self) -> AsyncIterator[AccessRepository]:
        async with self._database.transaction() as session:
            yield AccessRepository(session)

    def check(self, principal: Principal | None, permission: Permission | None) -> None:
        window = timedelta(minutes=self._policy.confirm_minutes)
        check_permission(principal, permission, self._clock.now(), window)

    # ---- login and sessions ------------------------------------------------

    async def login(self, name: str, password: str, code: str) -> str:
        """Return the session token. A wrong try is counted, and five in a row lock the login."""
        async with self._repository() as repository:
            user = await repository.user_by_name(name)
            password_is_right = await self._passwords.matches(user.password_hash if user else None, password)
            token = None
            if user and self._accept(user, code, password_is_right=password_is_right):
                token = self._start_session(repository, user.id)
        if token is None:
            raise LoginFailedError
        return token

    async def confirm(self, principal: Principal, code: str) -> None:
        """Check a new one-time code before a sensitive change."""
        async with self._repository() as repository:
            user = await repository.user(principal.user_id)
            accepted = user is not None and self._accept(user, code, password_is_right=True)
            if accepted:
                await repository.set_session_time(principal.session_id, confirmed_at=self._clock.now())
        if not accepted:
            raise LoginFailedError

    def _accept(self, user: UserRow, code: str, *, password_is_right: bool) -> bool:
        now = self._clock.now()
        if user.status != AccountStatus.ACTIVE or (user.locked_until and now < user.locked_until):
            return False
        step = matching_step(self._read_code_secret(user), code, now, last_step=user.last_code_step)
        if password_is_right and step is not None:
            user.last_code_step, user.failed_tries, user.locked_until = step, 0, None
            return True
        user.failed_tries += 1
        if user.failed_tries >= _MAX_TRIES:
            user.failed_tries, user.locked_until = 0, now + _LOCK
        return False

    def _read_code_secret(self, user: UserRow) -> str:
        if user.code_secret is None:
            raise SecretUnreadableError("This person has no code secret.")
        return self._box.decrypt(user.code_secret, _code_purpose(user.id))

    def _start_session(self, repository: AccessRepository, user_id: UUID) -> str:
        token, now = new_token(), self._clock.now()
        repository.add(
            SessionRow(
                id=new_id(),
                token_hash=token_hash(token),
                user_id=user_id,
                created_at=now,
                last_seen_at=now,
                confirmed_at=now,
            )
        )
        return token

    async def principal(self, token: str, *, in_use: bool = True) -> Principal | None:
        """Who is signed in with this token, or None if the session has ended.

        With `in_use=False` this does not count as use, so a forgotten page still ends its session.
        """
        now = self._clock.now()
        async with self._repository() as repository:
            found = await repository.open_session(token_hash(token))
            if found is None:
                return None
            session, user = found
            idle = now - session.last_seen_at >= timedelta(minutes=self._policy.session_idle_minutes)
            if idle or now - session.created_at >= timedelta(hours=self._policy.session_hours):
                await repository.set_session_time(session.id, ended_at=now)
                return None
            if in_use and now - session.last_seen_at >= _SEEN_EVERY:
                await repository.set_session_time(session.id, last_seen_at=now)
            role = Role(user.role)
            return Principal(
                user.id, session.id, user.name, role, ROLE_PERMISSIONS[role], session.confirmed_at
            )

    async def logout(self, principal: Principal) -> None:
        async with self._repository() as repository:
            await repository.set_session_time(principal.session_id, ended_at=self._clock.now())

    # ---- people --------------------------------------------------------------

    async def accounts(self) -> list[Account]:
        async with self._repository() as repository:
            return [
                Account(row.id, row.name, Role(row.role), AccountStatus(row.status), row.created_at)
                for row in await repository.people()
            ]

    async def invite(self, name: str, role: Role, max_people: int | None = None) -> Invitation:
        async with self._repository() as repository:
            await repository.lock_people()
            people = await repository.people()
            if any(row.name.lower() == name.lower() for row in people):
                raise PersonRuleError("This name is already used.", action="Choose another name.")
            if role is Role.OWNER and any(is_owner(row) for row in people):
                raise PersonRuleError("There is already an owner, and there can be only one.")
            in_use = sum(row.status != AccountStatus.DISABLED for row in people)
            if max_people is not None and in_use >= max_people:
                raise PersonRuleError(
                    f"This application is limited to {max_people} people.", action="Disable someone first."
                )
            user = UserRow(
                id=new_id(), name=name, role=role, status=AccountStatus.INVITED, created_at=self._clock.now()
            )
            repository.add(user)
            return self._new_invitation(user)

    def _new_invitation(self, user: UserRow) -> Invitation:
        token, expires_at = new_token(), self._clock.now() + _INVITATION_LIFE
        user.status = AccountStatus.INVITED
        user.password_hash = user.code_secret = user.locked_until = None
        user.failed_tries = 0
        user.invitation_hash, user.invitation_expires_at = token_hash(token), expires_at
        return Invitation(user.id, token, expires_at)

    async def _invited(self, repository: AccessRepository, token: str) -> UserRow:
        user = await repository.user_by_invitation(token_hash(token))
        expires_at = user.invitation_expires_at if user else None
        if user is None or expires_at is None or self._clock.now() >= expires_at:
            raise LoginFailedError
        return user

    async def start_invitation(self, token: str) -> tuple[str, str]:
        """Return the name and a new secret for the phone's code app. The secret is shown only here."""
        secret = new_code_secret()
        register_secret(secret)
        async with self._repository() as repository:
            user = await self._invited(repository, token)
            user.code_secret = self._box.encrypt(secret, _code_purpose(user.id))
            return user.name, secret

    async def finish_invitation(self, token: str, password: str, code: str) -> None:
        saved = await self._passwords.hash(password)
        async with self._repository() as repository:
            user = await self._invited(repository, token)
            step = matching_step(self._read_code_secret(user), code, self._clock.now(), last_step=0)
            if step is None:
                raise LoginFailedError
            user.password_hash, user.last_code_step, user.status = saved, step, AccountStatus.ACTIVE
            user.invitation_hash = user.invitation_expires_at = None

    async def change_role(self, user_id: UUID, role: Role) -> None:
        if role is Role.OWNER:
            raise PersonRuleError("There can be only one owner.")
        async with self._repository() as repository:
            user = await self._other_person(repository, user_id)
            user.role = role
            await repository.end_sessions(user_id, self._clock.now())

    async def disable(self, user_id: UUID) -> None:
        async with self._repository() as repository:
            user = await self._other_person(repository, user_id)
            user.status = AccountStatus.DISABLED
            user.invitation_hash = user.invitation_expires_at = None
            await repository.end_sessions(user_id, self._clock.now())

    async def reset_login(self, user_id: UUID) -> Invitation:
        """For a lost phone or password: old sessions end and a new invitation starts."""
        async with self._repository() as repository:
            user = await self._person(repository, user_id)
            await repository.end_sessions(user_id, self._clock.now())
            return self._new_invitation(user)

    @staticmethod
    async def _person(repository: AccessRepository, user_id: UUID) -> UserRow:
        user = await repository.user(user_id)
        if user is None:
            raise PersonRuleError("This person does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return user

    async def _other_person(self, repository: AccessRepository, user_id: UUID) -> UserRow:
        user = await self._person(repository, user_id)
        if is_owner(user):
            raise PersonRuleError("The owner cannot be changed or disabled.")
        return user


class SecretStore:
    """Broker keys and similar. No web route returns them."""

    def __init__(self, database: Database, clock: Clock, box: SecretBox) -> None:
        self._database = database
        self._clock = clock
        self._box = box

    async def save(self, label: str, secret: str, *, by: UUID) -> None:
        register_secret(secret)
        values = {"secret": self._box.encrypt(secret, label), "saved_by": by, "saved_at": self._clock.now()}
        statement = insert(StoredSecretRow).values(label=label, **values)
        async with self._database.transaction() as session:
            await session.execute(statement.on_conflict_do_update(index_elements=["label"], set_=values))

    async def read(self, label: str) -> str:
        async with self._database.transaction() as session:
            row = await session.get(StoredSecretRow, label)
        if row is None:
            raise SecretUnreadableError("There is no stored secret with this name.")
        secret = self._box.decrypt(row.secret, label)
        register_secret(secret)
        return secret

    async def unreadable(self) -> list[str]:
        """After a move to another computer: does the master key still fit?"""
        async with self._database.transaction() as session:
            secrets = list(await session.scalars(select(StoredSecretRow).order_by(StoredSecretRow.label)))
            people = list(await session.scalars(select(UserRow).order_by(UserRow.name)))
        items = [(f"The stored secret {row.label}", row.secret, row.label) for row in secrets]
        items += [
            (f"The phone code of {row.name}", row.code_secret, _code_purpose(row.id))
            for row in people
            if row.code_secret is not None
        ]
        return [name for name, secret, purpose in items if not self._opens(secret, purpose)]

    def _opens(self, secret: bytes, purpose: str) -> bool:
        try:
            self._box.decrypt(secret, purpose)
        except SecretUnreadableError:
            return False
        return True

    async def delete(self, label: str) -> None:
        async with self._database.transaction() as session:
            await session.execute(delete(StoredSecretRow).where(StoredSecretRow.label == label))
