"""Named errors. Every one has a code, a plain message and advice, and says if a retry can help."""

from enum import StrEnum
from typing import ClassVar


class ErrorCode(StrEnum):
    INPUT_INVALID = "INPUT_INVALID"
    INPUT_NOT_FOUND = "INPUT_NOT_FOUND"
    INPUT_TOO_LARGE = "INPUT_TOO_LARGE"
    INPUT_WRONG_STATE = "INPUT_WRONG_STATE"
    PARAM_OUT_OF_RANGE = "PARAM_OUT_OF_RANGE"

    ACCESS_DENIED = "ACCESS_DENIED"
    ACCESS_CONFIRM_NEEDED = "ACCESS_CONFIRM_NEEDED"
    ACCESS_TOO_MANY_REQUESTS = "ACCESS_TOO_MANY_REQUESTS"
    LOGIN_EXPIRED = "LOGIN_EXPIRED"

    DATA_STALE = "DATA_STALE"
    DATA_GAP = "DATA_GAP"
    DATA_BAD_PRICE = "DATA_BAD_PRICE"

    RISK_REFUSED = "RISK_REFUSED"
    RISK_RULE_FAILED = "RISK_RULE_FAILED"

    BROKER_DOWN = "BROKER_DOWN"
    BROKER_REJECTED = "BROKER_REJECTED"
    BROKER_RATE_LIMIT = "BROKER_RATE_LIMIT"
    BROKER_LOGIN_NEEDED = "BROKER_LOGIN_NEEDED"

    ORDER_UNKNOWN = "ORDER_UNKNOWN"
    ORDER_DUPLICATE = "ORDER_DUPLICATE"

    LEDGER_MISMATCH = "LEDGER_MISMATCH"

    LOOK_AHEAD = "LOOK_AHEAD"
    HOLDOUT_USED = "HOLDOUT_USED"

    MODEL_LATE = "MODEL_LATE"
    MODEL_DRIFT = "MODEL_DRIFT"

    DISK_LOW = "DISK_LOW"
    CLOCK_DRIFT = "CLOCK_DRIFT"
    PROCESS_STOPPED = "PROCESS_STOPPED"
    SYSTEM_CONFIG = "SYSTEM_CONFIG"
    SYSTEM_UNAVAILABLE = "SYSTEM_UNAVAILABLE"
    SYSTEM_UNEXPECTED = "SYSTEM_UNEXPECTED"


_TEMPORARY = {
    ErrorCode.ACCESS_TOO_MANY_REQUESTS,
    ErrorCode.BROKER_DOWN,
    ErrorCode.BROKER_RATE_LIMIT,
    ErrorCode.SYSTEM_UNAVAILABLE,
}


class AppError(Exception):
    """Base class. `codes` lists what a family may use; the first one is its default.

    The message is shown to people, so it must never contain a secret.
    """

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.SYSTEM_UNEXPECTED,)

    def __init__(
        self,
        message: str,
        *,
        action: str = "",
        code: ErrorCode | None = None,
        retry_after: float | None = None,
    ) -> None:
        self.code = code or self.codes[0]
        if self.code not in self.codes:
            raise ValueError(f"{type(self).__name__} cannot use the code {self.code}")
        super().__init__(f"{self.code}: {message}")
        self.message = message
        self.action = action
        self.retry_after = retry_after
        """Seconds to wait, when the other side said so."""
        self.retryable = self.code in _TEMPORARY


class InputError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_TOO_LARGE,
        ErrorCode.INPUT_WRONG_STATE,
        ErrorCode.PARAM_OUT_OF_RANGE,
    )


class AccessError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.ACCESS_DENIED,
        ErrorCode.ACCESS_CONFIRM_NEEDED,
        ErrorCode.ACCESS_TOO_MANY_REQUESTS,
        ErrorCode.LOGIN_EXPIRED,
    )


class DataError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.DATA_STALE,
        ErrorCode.DATA_GAP,
        ErrorCode.DATA_BAD_PRICE,
    )


class RiskError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.RISK_REFUSED,
        ErrorCode.RISK_RULE_FAILED,
    )


class BrokerError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.BROKER_DOWN,
        ErrorCode.BROKER_REJECTED,
        ErrorCode.BROKER_RATE_LIMIT,
        ErrorCode.BROKER_LOGIN_NEEDED,
    )


class OrderError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.ORDER_UNKNOWN,
        ErrorCode.ORDER_DUPLICATE,
    )


class LedgerError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.LEDGER_MISMATCH,)


class ResearchError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.LOOK_AHEAD,
        ErrorCode.HOLDOUT_USED,
    )


class ModelError(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.MODEL_LATE,
        ErrorCode.MODEL_DRIFT,
    )


class SystemProblem(AppError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.SYSTEM_UNEXPECTED,
        ErrorCode.SYSTEM_UNAVAILABLE,
        ErrorCode.SYSTEM_CONFIG,
        ErrorCode.DISK_LOW,
        ErrorCode.CLOCK_DRIFT,
        ErrorCode.PROCESS_STOPPED,
    )
