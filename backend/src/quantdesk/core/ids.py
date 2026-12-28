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


_EMERGENCY_PREFIX = f"{ORDER_PREFIX}x"
"""No other order of ours starts like this, because x is not part of a hex number."""


def emergency_order_id(attempt_id: UUID) -> str:
    """As long as the ID of a normal order."""
    return f"{_EMERGENCY_PREFIX}{attempt_id.hex[1:]}"


def is_emergency(order_id: str) -> bool:
    return order_id.startswith(_EMERGENCY_PREFIX)
