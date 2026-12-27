from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class PerformanceError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_INVALID,)
