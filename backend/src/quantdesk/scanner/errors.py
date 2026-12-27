from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class ScanError(InputError):
    """The scan is not right, or does not exist."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_INVALID, ErrorCode.INPUT_NOT_FOUND)


class ConditionError(InputError):
    """A condition has a mistake."""
