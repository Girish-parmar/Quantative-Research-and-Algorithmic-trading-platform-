"""Errors of the emergency levels."""

from quantdesk.core.errors import BrokerError, ErrorCode, InputError


class EmergencyStateError(InputError):
    """What was asked does not fit the level now."""

    codes = (ErrorCode.INPUT_WRONG_STATE, ErrorCode.INPUT_INVALID, ErrorCode.INPUT_NOT_FOUND)


class CannotCloseError(BrokerError):
    """A position stays open although everything was tried. A person has to call the broker."""

    codes = (ErrorCode.BROKER_REJECTED, ErrorCode.BROKER_DOWN)
