from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class StrategyError(InputError):
    """The strategy has a mistake, does not exist, or may not do this now."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_WRONG_STATE,
    )
