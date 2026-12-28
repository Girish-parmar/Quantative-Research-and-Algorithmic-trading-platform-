from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, RiskError


class SlippageError(InputError):
    """A model or a market has impossible numbers."""


class IlliquidError(RiskError):
    """The order cannot be filled at a sensible price."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.RISK_REFUSED,)
