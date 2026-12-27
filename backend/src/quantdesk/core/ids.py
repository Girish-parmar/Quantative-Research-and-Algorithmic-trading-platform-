"""Unique IDs."""

import secrets
from uuid import UUID, uuid4

from quantdesk.core.clock import Clock

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RANDOM_BITS = 80
_TRACE_LENGTH = 26


def new_id() -> UUID:
    return uuid4()


def new_trace_id(clock: Clock) -> str:
    """A 26-character ULID: IDs made later sort later."""
    number = (int(clock.now().timestamp() * 1000) << _RANDOM_BITS) | secrets.randbits(_RANDOM_BITS)
    return "".join(_ALPHABET[(number >> (5 * place)) & 31] for place in reversed(range(_TRACE_LENGTH)))


ORDER_PREFIX = "qd-"


def client_order_id(intent_id: UUID) -> str:
    """The same intent always gives the same ID, so a repeat can be recognised."""
    return f"{ORDER_PREFIX}{intent_id.hex}"
