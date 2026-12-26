"""Tables for people, sessions and stored secrets."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Uuid,
    func,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.access.models import AccountStatus, Role
from quantdesk.core.database import Base

_PEOPLE_LOCK = 7_301_002


class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    role: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    password_hash: Mapped[str | None] = mapped_column(String(200))
    code_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    last_code_step: Mapped[int] = mapped_column(BigInteger, default=0)
    failed_tries: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invitation_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    invitation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("uq_users_name", text("lower(name)"), unique=True),
        Index("uq_users_owner", "role", unique=True, postgresql_where=text("role = 'owner'")),
    )


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StoredSecretRow(Base):
    __tablename__ = "stored_secrets"

    label: Mapped[str] = mapped_column(String(100), primary_key=True)
    secret: Mapped[bytes] = mapped_column(LargeBinary)
    saved_by: Mapped[UUID] = mapped_column(Uuid)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccessRepository:
    """Rows are locked when read, so two requests cannot use the same code or invitation."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, row: UserRow | SessionRow) -> None:
        self._session.add(row)

    async def lock_people(self) -> None:
        await self._session.execute(select(func.pg_advisory_xact_lock(_PEOPLE_LOCK)))

    async def people(self) -> list[UserRow]:
        return list(await self._session.scalars(select(UserRow).order_by(UserRow.created_at, UserRow.name)))

    async def user(self, user_id: UUID) -> UserRow | None:
        return await self._session.get(UserRow, user_id, with_for_update=True)

    async def user_by_name(self, name: str) -> UserRow | None:
        query = select(UserRow).where(func.lower(UserRow.name) == name.lower())
        return (await self._session.scalars(query.with_for_update())).one_or_none()

    async def user_by_invitation(self, invitation_hash: str) -> UserRow | None:
        query = select(UserRow).where(UserRow.invitation_hash == invitation_hash)
        return (await self._session.scalars(query.with_for_update())).one_or_none()

    async def open_session(self, token_hash: str) -> tuple[SessionRow, UserRow] | None:
        query = select(SessionRow, UserRow).join(UserRow, UserRow.id == SessionRow.user_id)
        query = query.where(
            SessionRow.token_hash == token_hash,
            SessionRow.ended_at.is_(None),
            UserRow.status == AccountStatus.ACTIVE,
        )
        row = (await self._session.execute(query)).one_or_none()
        return None if row is None else (row[0], row[1])

    async def set_session_time(self, session_id: UUID, **times: datetime) -> None:
        await self._session.execute(update(SessionRow).where(SessionRow.id == session_id).values(**times))

    async def end_sessions(self, user_id: UUID, now: datetime) -> None:
        statement = update(SessionRow).where(SessionRow.user_id == user_id, SessionRow.ended_at.is_(None))
        await self._session.execute(statement.values(ended_at=now))


def is_owner(row: UserRow) -> bool:
    return row.role == Role.OWNER
