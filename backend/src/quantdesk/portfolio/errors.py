from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, LedgerError


class PortfolioError(InputError):
    """A request that does not fit the account."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_INVALID, ErrorCode.INPUT_NOT_FOUND)


class LedgerMismatchError(LedgerError):
    """The ledger does not add up. Nothing was saved."""
