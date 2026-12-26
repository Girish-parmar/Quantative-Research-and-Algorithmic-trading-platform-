"""Ways to reach someone outside the application. A new one is a new class in `build_channels`."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

import httpx
from pydantic import SecretStr

from quantdesk.core.config import NotificationSettings
from quantdesk.notifications.errors import ChannelError

_SECONDS = 10
_TELEGRAM_LIMIT = 4096  # core.telegram.org/bots/api#sendmessage, checked 2026-12-26


class Channel(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def setting(self) -> str:
        """The personal setting that holds the address."""

    async def send(self, address: str, title: str, text: str) -> None:
        """Raise ChannelError if the message was not accepted."""


class TelegramChannel:
    name = "telegram"
    setting = "notifications.telegram_chat"

    def __init__(self, token: SecretStr, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._token = token
        self._transport = transport

    async def send(self, address: str, title: str, text: str) -> None:
        url = f"https://api.telegram.org/bot{self._token.get_secret_value()}/sendMessage"
        message = {"chat_id": address, "text": f"{title}\n\n{text}"[:_TELEGRAM_LIMIT]}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=_SECONDS) as client:
                status = (await client.post(url, json=message)).status_code
        except httpx.HTTPError:
            status = None
        # Raised out here, because the original error holds the address with the token.
        if status is None:
            raise ChannelError("Telegram could not be reached.")
        if status != httpx.codes.OK:
            raise ChannelError(f"Telegram refused the message (status {status}).")


class EmailChannel:
    """Port 465 is encrypted from the start. Any other port must switch to encryption first."""

    name = "email"
    setting = "notifications.email"

    def __init__(self, settings: NotificationSettings) -> None:
        self._settings = settings

    async def send(self, address: str, title: str, text: str) -> None:
        message = EmailMessage()
        message["From"] = self._settings.email_from
        message["To"] = address
        message["Subject"] = " ".join(title.split())
        message.set_content(text)
        try:
            await asyncio.to_thread(self._send, message)
        except (smtplib.SMTPException, OSError) as error:
            raise ChannelError(
                f"The email server did not accept the message ({type(error).__name__})."
            ) from None

    def _send(self, message: EmailMessage) -> None:
        settings, context = self._settings, ssl.create_default_context()
        if settings.email_port == smtplib.SMTP_SSL_PORT:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                settings.email_host, settings.email_port, timeout=_SECONDS, context=context
            )
        else:
            server = smtplib.SMTP(settings.email_host, settings.email_port, timeout=_SECONDS)
        with server:
            if settings.email_port != smtplib.SMTP_SSL_PORT:
                server.starttls(context=context)
            if settings.email_password is not None:
                server.login(settings.email_user, settings.email_password.get_secret_value())
            server.send_message(message)


def build_channels(settings: NotificationSettings) -> list[Channel]:
    """In the order they are tried."""
    channels: list[Channel] = []
    if settings.telegram_token is not None:
        channels.append(TelegramChannel(settings.telegram_token))
    if settings.email_host:
        channels.append(EmailChannel(settings))
    return channels
