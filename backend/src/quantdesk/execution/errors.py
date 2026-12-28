from typing import ClassVar

from quantdesk.core.errors import BrokerError, ErrorCode, InputError


class NoOrderError(InputError):
    """A step of a strategy cannot become an order. Nothing was sent."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_WRONG_STATE,)


class StrategyStoppedError(BrokerError):
    """The broker refused or never received an order, so the strategy was paused or closed."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.BROKER_REJECTED,)


class CannotLeaveError(BrokerError):
    """A position should be closed, but its orders fail again and again."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.BROKER_REJECTED,)
