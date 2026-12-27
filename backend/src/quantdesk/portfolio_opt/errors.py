from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class PortfolioPlanError(InputError):
    """This plan does not exist, or it cannot be made in this way."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_INVALID, ErrorCode.INPUT_NOT_FOUND)
