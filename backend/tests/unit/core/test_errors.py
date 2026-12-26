import pytest

from quantdesk.core.clock import ClockError
from quantdesk.core.config import ConfigError
from quantdesk.core.domain import InvalidRecordError
from quantdesk.core.errors import AppError, BrokerError, ErrorCode, InputError, OrderError
from quantdesk.core.events import UnknownEventError
from quantdesk.core.money import CurrencyMismatchError, InvalidAmountError
from quantdesk.core.state_machine import ForbiddenTransitionError

REQUIRED = [
    "INPUT_INVALID",
    "PARAM_OUT_OF_RANGE",
    "ACCESS_DENIED",
    "LOGIN_EXPIRED",
    "DATA_STALE",
    "DATA_GAP",
    "DATA_BAD_PRICE",
    "RISK_REFUSED",
    "RISK_RULE_FAILED",
    "BROKER_DOWN",
    "BROKER_REJECTED",
    "BROKER_RATE_LIMIT",
    "BROKER_LOGIN_NEEDED",
    "ORDER_UNKNOWN",
    "ORDER_DUPLICATE",
    "LEDGER_MISMATCH",
    "LOOK_AHEAD",
    "HOLDOUT_USED",
    "MODEL_LATE",
    "MODEL_DRIFT",
    "DISK_LOW",
    "CLOCK_DRIFT",
    "PROCESS_STOPPED",
]


def test_every_code_in_the_design_exists() -> None:
    assert set(REQUIRED) <= {code.value for code in ErrorCode}


def test_an_error_carries_what_the_api_needs() -> None:
    error = InputError("The price is missing.", action="Enter a price.")
    assert (error.code, error.message, error.action) == (
        "INPUT_INVALID",
        "The price is missing.",
        "Enter a price.",
    )
    assert error.retryable is False
    assert str(error) == "INPUT_INVALID: The price is missing."


def test_only_temporary_problems_may_be_tried_again() -> None:
    assert BrokerError("x", code=ErrorCode.BROKER_DOWN).retryable
    assert BrokerError("x", code=ErrorCode.BROKER_RATE_LIMIT, retry_after=3).retry_after == 3
    for code in (ErrorCode.BROKER_REJECTED, ErrorCode.BROKER_LOGIN_NEEDED):
        assert not BrokerError("x", code=code).retryable
    for code in (ErrorCode.ORDER_UNKNOWN, ErrorCode.ORDER_DUPLICATE):
        assert not OrderError("x", code=code).retryable


def test_a_code_from_another_family_is_refused() -> None:
    with pytest.raises(ValueError, match="ORDER_UNKNOWN"):
        BrokerError("x", code=ErrorCode.ORDER_UNKNOWN)


@pytest.mark.parametrize(
    "kind",
    [
        ClockError,
        ConfigError,
        InvalidRecordError,
        UnknownEventError,
        CurrencyMismatchError,
        InvalidAmountError,
        ForbiddenTransitionError,
    ],
)
def test_every_core_error_is_a_named_app_error(kind: type[AppError]) -> None:
    assert issubclass(kind, AppError)
    assert kind("x").code in ErrorCode
