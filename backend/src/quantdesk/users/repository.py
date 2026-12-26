"""Profile table."""

from uuid import UUID

from sqlalchemy import ForeignKey, String, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from quantdesk.core.database import Base


class ProfileRow(Base):
    __tablename__ = "user_profiles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(50))


class ProfileRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def display_names(self) -> dict[UUID, str]:
        return {row.user_id: row.display_name for row in await self._session.scalars(select(ProfileRow))}

    async def save(self, user_id: UUID, display_name: str) -> None:
        statement = insert(ProfileRow).values(user_id=user_id, display_name=display_name)
        await self._session.execute(
            statement.on_conflict_do_update(index_elements=["user_id"], set_={"display_name": display_name})
        )
