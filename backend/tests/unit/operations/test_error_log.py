import logging
import sys

import pytest

from quantdesk.core.errors import BrokerError, ErrorCode, SystemProblem
from quantdesk.core.logging import forget_secrets, register_secret, trace_context
from quantdesk.notifications.models import Severity
from quantdesk.operations.error_log import ErrorCollector, severity_of

LOGGER = logging.getLogger("test.collector")


@pytest.fixture
def collector() -> ErrorCollector:
    return ErrorCollector()


def log(collector: ErrorCollector, error: Exception, trace_id: str = "t1") -> None:
    try:
        raise error
    except type(error):
        info = sys.exc_info()
    with trace_context(trace_id):
        collector.handle(LOGGER.makeRecord("test.collector", logging.ERROR, "f", 1, "job.failed", (), info))


def test_repeats_are_grouped_and_counted(collector: ErrorCollector) -> None:
    for number in range(50):
        log(collector, ValueError(f"order {number} is wrong"), f"t{number}")
    (found,) = collector.take()
    assert found.count == 50
    assert found.trace_id == "t49"
    assert found.code == ErrorCode.SYSTEM_UNEXPECTED
    assert collector.take() == []


def test_different_problems_are_kept_apart(collector: ErrorCollector) -> None:
    log(collector, ValueError("x"))
    log(collector, KeyError("x"))
    log(collector, BrokerError("no answer"))
    log(collector, BrokerError("login", code=ErrorCode.BROKER_LOGIN_NEEDED))
    assert len({item.fingerprint for item in collector.take()}) == 4


def test_the_first_cause_inside_a_group_is_used(collector: ErrorCollector) -> None:
    log(collector, ExceptionGroup("handlers failed", [BrokerError("no answer")]))
    assert collector.take()[0].code == ErrorCode.BROKER_DOWN


def test_secrets_are_removed_and_long_text_is_cut(collector: ErrorCollector) -> None:
    register_secret("hunter-33")
    try:
        log(collector, ValueError("hunter-33 " + "x" * 5000))
    finally:
        forget_secrets()
    message = collector.take()[0].message
    assert "hunter-33" not in message
    assert len(message) <= 500


def test_a_flood_of_different_errors_cannot_fill_the_memory(collector: ErrorCollector) -> None:
    for number in range(2000):
        collector.handle(LOGGER.makeRecord(f"m{number}", logging.ERROR, "f", 1, "x", (), None))
    found = collector.take()
    assert len(found) <= 201
    assert sum(item.count for item in found) == 2000


def test_errors_that_could_not_be_saved_are_kept(collector: ErrorCollector) -> None:
    log(collector, ValueError("x"))
    taken = collector.take()
    log(collector, ValueError("x"))
    collector.put_back(taken)
    assert [item.count for item in collector.take()] == [2]


def test_only_errors_are_collected(collector: ErrorCollector) -> None:
    logger = logging.Logger("quiet")
    logger.addHandler(collector)
    logger.warning("not an error")
    assert collector.take() == []


@pytest.mark.parametrize(
    ("code", "severity"),
    [
        (ErrorCode.LEDGER_MISMATCH, Severity.CRITICAL),
        (ErrorCode.ORDER_UNKNOWN, Severity.CRITICAL),
        (ErrorCode.PROCESS_STOPPED, Severity.CRITICAL),
        (ErrorCode.DATA_STALE, Severity.HIGH),
        (ErrorCode.DISK_LOW, Severity.HIGH),
        (SystemProblem.codes[0], Severity.HIGH),
        (ErrorCode.MODEL_DRIFT, Severity.MEDIUM),
    ],
)
def test_severity(code: ErrorCode, severity: Severity) -> None:
    assert severity_of(code) is severity
