from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class OptimizeError(InputError):
    """This search does not exist, or it cannot be made in this way."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_WRONG_STATE,
    )
