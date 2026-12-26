"""Encryption, one-time codes and tokens. The key lives in the environment, never in the database."""

import base64
import binascii
import hashlib
import hmac
import secrets
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from quantdesk.access.errors import SecretUnreadableError

_VERSION = b"\x01"
_NONCE_BYTES = 12
_STEP_SECONDS = 30
_CODE_DIGITS = 6


class SecretBox:
    """AES-256-GCM. `purpose` ties a secret to its place, so it cannot be moved to another row."""

    def __init__(self, key: str) -> None:
        self._cipher = AESGCM(base64.b64decode(key))

    def encrypt(self, secret: str, purpose: str) -> bytes:
        nonce = secrets.token_bytes(_NONCE_BYTES)
        return _VERSION + nonce + self._cipher.encrypt(nonce, secret.encode(), purpose.encode())

    def decrypt(self, data: bytes, purpose: str) -> str:
        nonce, body = data[1 : 1 + _NONCE_BYTES], data[1 + _NONCE_BYTES :]
        if data[:1] != _VERSION or not body:
            raise SecretUnreadableError("A stored secret has an unknown format.")
        try:
            return self._cipher.decrypt(nonce, body, purpose.encode()).decode()
        except InvalidTag:
            raise SecretUnreadableError(
                "A stored secret cannot be read.", action="Check that MASTER_KEY is the original one."
            ) from None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """Tokens are long and random, so a plain hash is enough to store them safely."""
    return hashlib.sha256(token.encode()).hexdigest()


# ---- one-time codes (RFC 6238: SHA-1, 30 seconds, 6 digits, as phone apps expect) ----


def new_code_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_step(moment: datetime) -> int:
    return int(moment.timestamp()) // _STEP_SECONDS


def _code(secret: str, step: int) -> str:
    try:
        key = base64.b32decode(secret)
    except binascii.Error:
        raise SecretUnreadableError("A stored code secret is damaged.") from None
    digest = hmac.digest(key, step.to_bytes(8, "big"), "sha1")
    offset = digest[-1] & 15
    number = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return str(number % 10**_CODE_DIGITS).zfill(_CODE_DIGITS)


def one_time_code(secret: str, moment: datetime) -> str:
    return _code(secret, code_step(moment))


def matching_step(secret: str, code: str, moment: datetime, *, last_step: int) -> int | None:
    """The time step this code belongs to, or None. A step that was used before never matches."""
    now = code_step(moment)
    for step in (now - 1, now, now + 1):
        if step > last_step and hmac.compare_digest(_code(secret, step).encode(), code.encode()):
            return step
    return None
