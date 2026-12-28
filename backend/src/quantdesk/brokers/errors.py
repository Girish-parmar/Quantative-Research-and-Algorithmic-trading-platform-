from typing import ClassVar

from quantdesk.core.errors import BrokerError, ErrorCode, InputError


class BrokerRejectedError(BrokerError):
    """The broker, or our own check before sending, gave a clear no. The order does not exist there."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.BROKER_REJECTED,)


class BrokerDownError(BrokerError):
    """No clear answer. After a submit this means that the order may exist."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.BROKER_DOWN,)


class BrokerLoginError(BrokerError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.BROKER_LOGIN_NEEDED,)


class ConnectionSettingsError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_WRONG_STATE,
    )
