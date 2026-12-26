"""Errors of the access module."""

from typing import ClassVar

from quantdesk.core.errors import AccessError, ErrorCode, InputError, SystemProblem


class LoginFailedError(AccessError):
    """One answer for every cause, so it does not help someone who is guessing."""

    def __init__(self) -> None:
        super().__init__(
            "The name, password or code is wrong, or there were too many tries.",
            action="Check them, use a new code, or wait 15 minutes.",
        )


class LoginNeededError(AccessError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.LOGIN_EXPIRED,)


class ConfirmNeededError(AccessError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.ACCESS_CONFIRM_NEEDED,)


class PersonRuleError(InputError):
    """A name is taken, there would be two owners, or the person does not exist."""


class SecretUnreadableError(SystemProblem):
    """A stored secret is missing, was changed, or belongs to another key."""
