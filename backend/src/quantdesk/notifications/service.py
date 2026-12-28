"""Save alerts, send them by their rules, and keep trying until they arrive."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import time, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.ids import new_id
from quantdesk.core.logging import clean_text, log_event
from quantdesk.notifications.channels import Channel
from quantdesk.notifications.errors import AlertNotFoundError, ChannelError
from quantdesk.notifications.models import (
    Alert,
    Delivery,
    Notice,
    QuietHours,
    Severity,
    first_due,
    next_due,
)
from quantdesk.notifications.repository import AlertRepository
from quantdesk.settings.ports import SettingsReader

_LOGGER = logging.getLogger(__name__)
_CLAIM = timedelta(minutes=2)
_AT_ONCE = {Severity.CRITICAL, Severity.HIGH}
_TITLE_LENGTH = 200

type Recipients = Callable[[], Awaitable[Sequence[UUID]]]
type _Addresses = list[tuple[Channel, str]]


def _message(alerts: Sequence[Alert | Notice]) -> tuple[str, str]:
    """The title and text. Several smaller alerts share one summary."""
    if len(alerts) > 1:
        lines = (f"- {alert.title}: {alert.body}" for alert in alerts)
        return f"Summary: {len(alerts)} alerts", "\n".join(lines)
    alert = alerts[0]
    trace = f"\n\nTrace ID: {alert.trace_id}" if alert.trace_id else ""
    return f"[{alert.severity.upper()}] {alert.title}", alert.body + trace


class NotificationService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        settings: SettingsReader,
        channels: Sequence[Channel],
        recipients: Recipients,
    ) -> None:
        self._database = database
        self._clock = clock
        self._settings = settings
        self._channels = channels
        self.recipients = recipients
        self._remembered: Mapping[UUID, _Addresses] = {}

    # ---- new alerts ----

    async def raise_alert(self, notice: Notice, session: AsyncSession | None = None) -> None:
        if session is None:
            async with self._database.transaction() as own:
                await self._add(own, notice)
        else:
            await self._add(session, notice)

    async def _add(self, session: AsyncSession, notice: Notice) -> None:
        now, people = self._clock.now(), await self.recipients()
        log_event(
            _LOGGER, logging.WARNING, "alert.raised", code=notice.code, title=notice.title, people=len(people)
        )
        for user_id in people:
            alert = Alert(
                id=new_id(),
                user_id=user_id,
                severity=notice.severity,
                code=notice.code,
                title=clean_text(notice.title)[:_TITLE_LENGTH],
                body=clean_text(notice.body),
                trace_id=notice.trace_id,
                created_at=now,
                accepted_at=None,
            )
            due = first_due(notice.severity, now, await self._quiet_hours(user_id))
            await AlertRepository(session).add(alert, due)

    async def _quiet_hours(self, user_id: UUID) -> QuietHours:
        keys = ("notifications.quiet_start", "notifications.quiet_end", "display.time_zone")
        start, end, zone = [str(await self._settings.get(key, user_id)) for key in keys]
        return QuietHours(time.fromisoformat(start), time.fromisoformat(end), zone)

    # ---- sending ----

    async def deliver_due(self, limit: int = 100) -> int:
        """Send what is due and return the number of alerts handled. Safe in several processes at once."""
        now = self._clock.now()
        async with self._database.transaction() as session:
            claimed = await AlertRepository(session).claim_due(now, now + _CLAIM, limit)
        attempts = {alert.id: count for alert, count in claimed}
        batches: list[list[Alert]] = []
        summaries: defaultdict[UUID, list[Alert]] = defaultdict(list)
        for alert, _ in claimed:
            if alert.severity in _AT_ONCE:
                batches.append([alert])
            else:
                summaries[alert.user_id].append(alert)
        await asyncio.gather(*(self._deliver(batch, attempts) for batch in [*batches, *summaries.values()]))
        return len(claimed)

    async def _deliver(self, alerts: list[Alert], attempts: Mapping[UUID, int]) -> None:
        severity = alerts[0].severity
        addresses = await self._addresses(alerts[0].user_id)
        results = await self._send(addresses, severity, *_message(alerts))
        now = self._clock.now()
        # Without any channel the inbox is all there is, so a normal alert is finished.
        sent = None in results.values() or (not addresses and severity is not Severity.CRITICAL)
        async with self._database.transaction() as session:
            repository = AlertRepository(session)
            for alert in alerts:
                await repository.add_deliveries(
                    Delivery(alert.id, name, now, error) for name, error in results.items()
                )
                due = next_due(severity, now, sent=sent, attempts=attempts[alert.id])
                await repository.reschedule(alert.id, due)

    async def _addresses(self, user_id: UUID) -> _Addresses:
        found = [(c, str(await self._settings.get(c.setting, user_id))) for c in self._channels]
        return [(channel, address) for channel, address in found if address]

    async def _send(
        self, addresses: _Addresses, severity: Severity, title: str, text: str
    ) -> dict[str, str | None]:
        """Critical uses every channel at once. Others stop at the first that works. None means sent."""
        if severity is Severity.CRITICAL:
            errors = await asyncio.gather(*(self._try(c, address, title, text) for c, address in addresses))
            return {channel.name: error for (channel, _), error in zip(addresses, errors, strict=True)}
        results: dict[str, str | None] = {}
        for channel, address in addresses:
            results[channel.name] = await self._try(channel, address, title, text)
            if results[channel.name] is None:
                break
        return results

    @staticmethod
    async def _try(channel: Channel, address: str, title: str, text: str) -> str | None:
        """Return the problem, if any. No fault in one channel may stop the others."""
        try:
            await channel.send(address, title, text)
        except ChannelError as error:
            problem = error.message
        except Exception as error:  # noqa: BLE001 - reported in the delivery record
            problem = f"Unexpected {type(error).__name__}."
        else:
            return None
        log_event(_LOGGER, logging.WARNING, "alert.not_sent", channel=channel.name, problem=problem)
        return problem

    async def remember_addresses(self) -> None:
        """Keep the addresses in memory, for when the database is down."""
        self._remembered = {user_id: await self._addresses(user_id) for user_id in await self.recipients()}

    def addresses(self) -> dict[UUID, dict[str, str]]:
        """What is kept in memory, so that a process can also keep it on its disk."""
        return {
            person: {c.name: address for c, address in known} for person, known in self._remembered.items()
        }

    def restore_addresses(self, known: Mapping[UUID, Mapping[str, str]]) -> None:
        self._remembered = {
            person: [(c, names[c.name]) for c in self._channels if c.name in names]
            for person, names in known.items()
        }

    async def send_directly(self, notice: Notice) -> None:
        title, text = _message([notice])
        for addresses in self._remembered.values():
            await self._send(addresses, Severity.CRITICAL, title, clean_text(text))

    async def send_test(self, user_id: UUID) -> dict[str, str | None]:
        """Try every channel of one person and report each result."""
        text = "This is a test. No action is needed."
        return await self._send(await self._addresses(user_id), Severity.CRITICAL, "Test alert", text)

    # ---- reading ----

    async def inbox(self, user_id: UUID, *, open_only: bool = False, limit: int = 100) -> list[Alert]:
        async with self._database.transaction() as session:
            return await AlertRepository(session).inbox(user_id, open_only=open_only, limit=limit)

    async def accept(self, alert_id: UUID, user_id: UUID) -> None:
        async with self._database.transaction() as session:
            found = await AlertRepository(session).accept(alert_id, user_id, self._clock.now())
        if not found:
            raise AlertNotFoundError("You have no such alert.")

    async def deliveries(self, limit: int = 100) -> list[Delivery]:
        async with self._database.transaction() as session:
            return await AlertRepository(session).deliveries(limit)
