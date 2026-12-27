from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, LedgerError, OrderError


class OrderStateError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_WRONG_STATE, ErrorCode.INPUT_NOT_FOUND)


class DuplicateOrderError(OrderError):
    """This order was sent already, or somebody else is sending it now."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.ORDER_DUPLICATE,)


class RecordsDifferError(LedgerError):
    """Our records and the broker do not agree. The broker is right about what it holds."""
