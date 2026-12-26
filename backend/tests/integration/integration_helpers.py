"""Values and steps shared by the API tests."""

from dataclasses import dataclass

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from quantdesk.access.crypto import one_time_code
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
