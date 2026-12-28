import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from integration_helpers import browser, sign_in

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.database import Database
from quantdesk.core.logging import forget_secrets, register_secret
from quantdesk.notifications.channels import Channel
from quantdesk.notifications.errors import AlertNotFoundError, ChannelError
from quantdesk.notifications.models import Notice, Severity
from quantdesk.notifications.service import NotificationService
from quantdesk.settings.service import SettingsService

ANNA, BEN = uuid4(), uuid4()
MINUTE = timedelta(minutes=1)
CRITICAL = Notice(Severity.CRITICAL, "LEDGER_MISMATCH", "Positions differ", "Check the account.")
HIGH = Notice(Severity.HIGH, "BROKER_DOWN", "Broker is down", "Waiting.")
MEDIUM = Notice(Severity.MEDIUM, "DATA_GAP", "One chart is missing", "Later.")


class FakeChannel:
    def __init__(self, name: str, setting: str) -> None:
        self.name, self.setting = name, setting
        self.broken = False
        self.fault: Exception | None = None
        self.sent: list[tuple[str, str, str]] = []

    async def send(self, address: str, title: str, text: str) -> None:
        if self.fault:
            raise self.fault
        if self.broken:
            raise ChannelError(f"{self.name} did not answer.")
        self.sent.append((address, title, text))


class Desk:
    def __init__(self, database: Database, clock: SimulatedClock) -> None:
        self.clock = clock
        self.telegram = FakeChannel("telegram", "notifications.telegram_chat")
        self.email = FakeChannel("email", "notifications.email")
        self.settings = SettingsService(database, clock)
        self.people = [ANNA]
        channels: list[Channel] = [self.telegram, self.email]
        self.service = NotificationService(database, clock, self.settings, channels, self.recipients)

    async def recipients(self) -> list[UUID]:
        return self.people

    async def counts_after_delivery(self) -> tuple[int, int]:
        await self.service.deliver_due()
        return len(self.telegram.sent), len(self.email.sent)


@pytest.fixture
async def desk(database: Database, clock: SimulatedClock) -> Desk:
    """It is 09:30 in New York. Quiet hours are 22:00 to 07:00."""
    made = Desk(database, clock)
    await made.settings.change("notifications.telegram_chat", "42", by=ANNA)
    await made.settings.change("notifications.email", "anna@example.com", by=ANNA)
    return made


async def test_a_critical_alert_ignores_quiet_hours_and_uses_two_channels(desk: Desk) -> None:
    desk.clock.advance(timedelta(hours=14))  # 23:30
    await desk.service.raise_alert(HIGH)
    await desk.service.raise_alert(CRITICAL)
    assert await desk.counts_after_delivery() == (1, 1)
    address, title, _ = desk.telegram.sent[0]
    assert address == "42"
    assert title == "[CRITICAL] Positions differ"
    desk.clock.advance(timedelta(hours=7, minutes=29))  # 06:59
    await desk.service.deliver_due()
    assert not any("Broker" in title for _, title, _ in desk.telegram.sent)
    desk.clock.advance(MINUTE)
    await desk.service.deliver_due()
    assert any("Broker" in title for _, title, _ in desk.telegram.sent)


async def test_a_failed_channel_falls_back_to_the_next(desk: Desk) -> None:
    desk.telegram.broken = True
    await desk.service.raise_alert(HIGH)
    assert await desk.counts_after_delivery() == (0, 1)
    results = [(d.channel, d.error) for d in await desk.service.deliveries()]
    assert results == [("telegram", "telegram did not answer."), ("email", None)]


async def test_a_channel_with_an_unexpected_fault_also_falls_back(desk: Desk) -> None:
    desk.telegram.fault = RuntimeError("a mistake in the code")
    await desk.service.raise_alert(HIGH)
    await desk.service.raise_alert(CRITICAL)
    assert await desk.counts_after_delivery() == (0, 2)
    errors = {d.error for d in await desk.service.deliveries() if d.channel == "telegram"}
    assert errors == {"Unexpected RuntimeError."}


async def test_a_high_alert_is_sent_once_on_the_first_working_channel(desk: Desk) -> None:
    await desk.service.raise_alert(HIGH)
    assert await desk.counts_after_delivery() == (1, 0)
    desk.clock.advance(timedelta(hours=3))
    assert await desk.counts_after_delivery() == (1, 0)


async def test_an_alert_waits_and_tries_again_when_every_channel_fails(desk: Desk) -> None:
    desk.telegram.broken = desk.email.broken = True
    await desk.service.raise_alert(HIGH)
    assert await desk.counts_after_delivery() == (0, 0)
    desk.telegram.broken = False
    assert await desk.counts_after_delivery() == (0, 0)  # not before its time
    desk.clock.advance(MINUTE)
    assert await desk.counts_after_delivery() == (1, 0)


async def test_a_critical_alert_repeats_until_it_is_accepted(desk: Desk) -> None:
    await desk.service.raise_alert(CRITICAL)
    assert await desk.counts_after_delivery() == (1, 1)
    desk.clock.advance(5 * MINUTE)
    assert await desk.counts_after_delivery() == (2, 2)
    alert = (await desk.service.inbox(ANNA))[0]
    with pytest.raises(AlertNotFoundError):
        await desk.service.accept(alert.id, BEN)
    await desk.service.accept(alert.id, ANNA)
    desk.clock.advance(timedelta(days=1))
    assert await desk.counts_after_delivery() == (2, 2)
    assert (await desk.service.inbox(ANNA))[0].accepted_at is not None
    assert await desk.service.inbox(ANNA, open_only=True) == []


async def test_smaller_alerts_come_together_in_one_summary(desk: Desk) -> None:
    for _ in range(3):
        await desk.service.raise_alert(MEDIUM)
    assert await desk.counts_after_delivery() == (0, 0)
    desk.clock.advance(timedelta(hours=22))
    assert await desk.counts_after_delivery() == (1, 0)
    assert desk.telegram.sent[0][1] == "Summary: 3 alerts"
    assert desk.telegram.sent[0][2].count("One chart is missing") == 3


async def test_every_alert_is_in_the_inbox_even_without_channels(desk: Desk) -> None:
    desk.people = [BEN]
    await desk.service.raise_alert(HIGH)
    assert await desk.counts_after_delivery() == (0, 0)
    assert [a.title for a in await desk.service.inbox(BEN)] == ["Broker is down"]
    assert await desk.service.inbox(ANNA) == []


async def test_two_senders_do_not_send_the_same_alert_twice(desk: Desk) -> None:
    await desk.service.raise_alert(HIGH)
    assert await desk.service.deliver_due() == 1
    assert await desk.service.deliver_due() == 0


async def test_a_sender_that_stops_halfway_loses_nothing(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    await desk.service.raise_alert(HIGH)

    async def stop(*_: object) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(desk.telegram, "send", stop)
        with pytest.raises(asyncio.CancelledError):
            await desk.service.deliver_due()
    desk.clock.advance(2 * MINUTE)
    assert await desk.counts_after_delivery() == (1, 0)


async def test_a_broken_channel_does_not_hold_back_other_people(desk: Desk) -> None:
    desk.people = [ANNA, BEN]
    await desk.settings.change("notifications.email", "ben@example.com", by=BEN)
    desk.telegram.broken = True
    await desk.service.raise_alert(CRITICAL)
    await desk.service.deliver_due()
    assert sorted(address for address, _, _ in desk.email.sent) == ["anna@example.com", "ben@example.com"]


async def test_secrets_are_removed_from_an_alert(desk: Desk) -> None:
    register_secret("hunter-22")
    try:
        await desk.service.raise_alert(Notice(Severity.HIGH, "X", "Bad", "The answer was hunter-22."))
    finally:
        forget_secrets()
    assert "hunter-22" not in (await desk.service.inbox(ANNA))[0].body


async def test_alerts_can_be_sent_while_the_database_is_down(desk: Desk) -> None:
    await desk.service.remember_addresses()

    async def fail() -> list[UUID]:
        raise OSError("database is down")

    desk.service.recipients = fail
    await desk.service.send_directly(CRITICAL)
    assert (len(desk.telegram.sent), len(desk.email.sent)) == (1, 1)


async def test_people_see_accept_and_test_only_their_own_alerts(container: Container) -> None:
    app = create_app(container)
    olive = (await container.access.invite("olive", Role.OWNER)).user_id
    vera = (await container.access.invite("vera", Role.VIEWER)).user_id
    async with browser(app) as first, browser(app) as second:
        first.cookies.set("__Host-session", await sign_in(container, olive))
        second.cookies.set("__Host-session", await sign_in(container, vera))
        await container.notifications.raise_alert(CRITICAL)
        mine = (await first.get("/api/v1/notifications")).json()
        assert [a["title"] for a in mine] == ["Positions differ"]
        assert (await second.get("/api/v1/notifications")).json() == []
        address = f"/api/v1/notifications/{mine[0]['id']}/accept"
        assert (await second.post(address)).status_code == 404
        assert (await first.post(address)).status_code == 200
        assert (await first.get("/api/v1/notifications?open_only=true")).json() == []
        assert (await second.post("/api/v1/notifications/test")).json() == {"channels": {}}
