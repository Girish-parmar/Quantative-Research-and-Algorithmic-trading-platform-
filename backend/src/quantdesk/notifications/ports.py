"""What other modules may use."""

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from quantdesk.notifications.models import Notice


class Notifier(Protocol):
    async def raise_alert(self, notice: Notice, session: AsyncSession | None = None) -> None:
        """Give a session to save the alert together with your own change."""

    async def send_directly(self, notice: Notice) -> None:
        """Send without the database, for when the database itself is the problem."""
