from typing import ClassVar

from quantdesk.core.errors import DataError, ErrorCode


class UnusablePriceError(DataError):
    """There is no price that a new entry may use."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.DATA_STALE,
        ErrorCode.DATA_GAP,
        ErrorCode.DATA_BAD_PRICE,
    )
