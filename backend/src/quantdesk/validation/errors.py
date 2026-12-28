from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, ResearchError


class ValidationError(InputError):
    """This check does not exist, or it cannot be made in this way."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_WRONG_STATE,
    )


class HoldoutError(ResearchError):
    """The prices of the final test are kept away from research, and the final test is made once."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.HOLDOUT_USED,)
