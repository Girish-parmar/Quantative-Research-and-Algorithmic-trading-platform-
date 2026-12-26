"""Errors of the notifications module."""

from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, SystemProblem


class AlertNotFoundError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)


class ChannelError(SystemProblem):
    """A channel did not accept a message. The text never holds a token or password."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.SYSTEM_UNAVAILABLE,)
