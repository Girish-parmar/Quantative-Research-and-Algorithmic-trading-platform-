"""Values and steps shared by the API tests."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from quantdesk.access.crypto import new_token, one_time_code, token_hash
from quantdesk.access.repository import SessionRow, UserRow
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock

ORIGIN = "http://127.0.0.1:5173"
LIMIT = 20
PASSWORD = "correct horse battery"  # noqa: S105


@dataclass
class Person:
    """Someone with a phone that shows codes, and a browser."""

    name: str
    secret: str
    browser: AsyncClient
    clock: SimulatedClock

    def code(self) -> str:
        return one_time_code(self.secret, self.clock.now())


def browser(app: FastAPI, address: str = "127.0.0.1") -> AsyncClient:
    transport = ASGITransport(app=app, client=(address, 1), raise_app_exceptions=False)
    return AsyncClient(transport=transport, base_url="https://test", headers={"Origin": ORIGIN})


async def sign_in(container: Container, user_id: UUID) -> str:
    """Prepare a session in the database, to keep these tests fast. The real login is in test_access."""
    token, now = new_token(), container.clock.now()
    async with container.database.transaction() as session:
        await session.execute(update(UserRow).where(UserRow.id == user_id).values(status="active"))
        times = {"created_at": now, "last_seen_at": now, "confirmed_at": now}
        session.add(SessionRow(id=uuid4(), token_hash=token_hash(token), user_id=user_id, **times))
    return token
