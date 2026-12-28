"""Values and steps shared by the API tests."""

import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from quantdesk.access.crypto import new_token, one_time_code, token_hash
from quantdesk.access.repository import SessionRow, UserRow
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.instruments.models import Instrument, Kind, Source

ORIGIN = "http://127.0.0.1:5173"
LIMIT = 20
PASSWORD = "correct horse battery"  # noqa: S105


@dataclass
class Person:
    """Someone with a phone that shows codes, and a browser."""

    name: str
    secret: str = field(repr=False)  # a failed test prints its values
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


async def add_share(container: Container, symbol: str = "ACME", kind: str = "share") -> UUID:
    """A made-up instrument. Its market is real only in name."""
    start = datetime(2000, 1, 3, tzinfo=UTC)
    item = Instrument(uuid4(), Kind(kind), symbol, "NYSE", "USD", Decimal(1), Decimal("0.01"), start)
    await container.instruments.add(item, {Source.ALPACA: symbol})
    return item.id


def close_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No name outside this computer has an address, and no proxy leads around that."""
    real = socket.getaddrinfo

    def only_here(host: Any, *rest: Any, **more: Any) -> Any:
        if host not in {"127.0.0.1", "localhost", None}:
            raise socket.gaierror(f"This test may not reach {host}.")
        return real(host, *rest, **more)

    monkeypatch.setattr(socket, "getaddrinfo", only_here)
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
