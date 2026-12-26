"""Errors of the instruments module."""

from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class InstrumentError(InputError):
    """The contract details are incomplete or contradict each other."""


class InstrumentNotFoundError(InputError):
    """There is no such instrument or symbol at that time. It is never guessed."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)
