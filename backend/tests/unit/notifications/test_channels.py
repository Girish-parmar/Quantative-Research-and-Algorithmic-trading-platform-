import asyncio
import json
import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from quantdesk.core.config import NotificationSettings
from quantdesk.notifications.channels import EmailChannel, TelegramChannel, build_channels
from quantdesk.notifications.errors import ChannelError

SETTINGS = NotificationSettings(
    email_host="mail.example.com",
    email_port=587,
    email_user="robot",
    email_from="robot@example.com",
    email_password=SecretStr("pw-9911"),
    telegram_token=SecretStr("123:abc-token"),
)
OFF = NotificationSettings(email_host="", email_port=587, email_user="", email_from="")


def telegram(answer: Callable[[httpx.Request], httpx.Response]) -> TelegramChannel:
    return TelegramChannel(SecretStr("123:abc-token"), httpx.MockTransport(answer))


async def test_telegram_sends_plain_text_to_the_chat() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    await telegram(answer).send("42", "Title", "<b>text</b>" + "x" * 5000)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.telegram.org/bot123:abc-token/sendMessage"
    assert body["chat_id"] == "42"
    assert body["text"].startswith("Title\n\n<b>text</b>")
    assert len(body["text"]) <= 4096
    assert "parse_mode" not in body


@pytest.mark.parametrize("status", [400, 401, 429, 500])
async def test_a_telegram_failure_never_shows_the_token(status: int) -> None:
    with pytest.raises(ChannelError) as caught:
        await telegram(lambda _: httpx.Response(status, json={"ok": False})).send("42", "t", "x")
    assert "abc-token" not in str(caught.value) + repr(caught.value.__cause__)


async def test_a_lost_connection_is_a_channel_error_without_the_token() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    with pytest.raises(ChannelError) as caught:
        await telegram(answer).send("42", "t", "x")
    assert "abc-token" not in str(caught.value)
    assert caught.value.__cause__ is None


class FakeMail:
    """Records the order of the steps."""

    steps: list[Any]

    def __init__(self, host: str, port: int, timeout: float) -> None:
        type(self).steps = [("connect", host, port)]

    def __enter__(self) -> "FakeMail":
        return self

    def __exit__(self, *_: object) -> None:
        self.steps.append("quit")

    def starttls(self, context: Any) -> None:
        assert context.check_hostname
        self.steps.append("encrypt")

    def login(self, user: str, password: str) -> None:
        self.steps.append(("login", user, password))

    def send_message(self, message: EmailMessage) -> None:
        self.steps.append(message)


async def test_email_is_encrypted_before_the_password_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smtplib, "SMTP", FakeMail)
    await EmailChannel(SETTINGS).send("anna@example.com", "Two\nlines\r\nBcc: evil@example.com", "Text ☃")
    assert FakeMail.steps[:3] == [
        ("connect", "mail.example.com", 587),
        "encrypt",
        ("login", "robot", "pw-9911"),
    ]
    message = FakeMail.steps[3]
    assert message["To"] == "anna@example.com"
    assert message["Subject"] == "Two lines Bcc: evil@example.com"
    assert message["Bcc"] is None
    assert "Text ☃" in message.get_content()


async def test_email_refuses_a_server_without_encryption() -> None:
    received = bytearray()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"220 test\r\n")
        while line := await reader.readline():
            received.extend(line)
            writer.write(b"221 bye\r\n" if line.upper().startswith(b"QUIT") else b"250 test\r\n")
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    settings = SETTINGS.model_copy(update={"email_host": "127.0.0.1", "email_port": port})
    try:
        with pytest.raises(ChannelError):
            await EmailChannel(settings).send("anna@example.com", "Title", "private text")
    finally:
        server.close()
    assert b"EHLO" in received.upper()
    assert b"private text" not in received
    assert b"AUTH" not in received


def test_only_configured_channels_are_used() -> None:
    assert [channel.name for channel in build_channels(SETTINGS)] == ["telegram", "email"]
    assert build_channels(OFF) == []
    empty = {**OFF.model_dump(), "telegram_token": "", "email_password": ""}
    assert build_channels(NotificationSettings.model_validate(empty)) == []
