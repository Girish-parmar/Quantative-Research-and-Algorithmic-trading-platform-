import io
import json
import logging
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import pytest

from quantdesk.core.errors import InputError
from quantdesk.core.logging import (
    configure_logging,
    forget_secrets,
    log_event,
    register_secret,
    trace_context,
)

SECRET = 'pl4nted/"s3cret"+value'  # noqa: S105
LOGGER = logging.getLogger("quantdesk.risk.service")


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    configure_logging("DEBUG", code_version="1.2.3", mode="paper", stream=stream)
    register_secret(SECRET)
    yield stream
    forget_secrets()
    root.handlers[:] = handlers
    root.setLevel(level)


def lines(output: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.getvalue().splitlines()]


def test_a_line_has_the_agreed_fields(output: io.StringIO) -> None:
    with trace_context("T1"):
        log_event(LOGGER, logging.INFO, "order.refused", order_id="qd-1", duration_ms=5)
    log_event(LOGGER, logging.INFO, "later")
    first, second = lines(output)
    assert first["time"].endswith("+00:00")
    assert first | {"time": ""} == {
        "time": "",
        "level": "INFO",
        "module": "quantdesk.risk.service",
        "event": "order.refused",
        "trace_id": "T1",
        "mode": "paper",
        "code_version": "1.2.3",
        "order_id": "qd-1",
        "duration_ms": 5,
    }
    assert second["trace_id"] is None


def plant_in_message() -> None:
    LOGGER.warning("login with %s failed", SECRET)


def plant_in_field() -> None:
    log_event(LOGGER, logging.INFO, "x", note=f"a{SECRET}b", deep={"list": [SECRET, (SECRET,)], SECRET: 1})


def plant_in_exception() -> None:
    try:
        try:
            raise ValueError(SECRET)
        except ValueError as error:
            raise RuntimeError(f"again {SECRET}") from error
    except RuntimeError:
        LOGGER.exception("failed")


def plant_in_object() -> None:
    class Thing:
        def __repr__(self) -> str:
            return f"Thing({SECRET})"

        __str__ = __repr__

    log_event(LOGGER, logging.INFO, "x", thing=Thing())


def plant_in_url() -> None:
    LOGGER.info("GET https://host/?q=%s", quote(SECRET, safe=""))


def plant_in_library() -> None:
    logging.getLogger("some.library").error("bad header %r", {"X": SECRET})


def plant_in_event_name() -> None:
    log_event(LOGGER, logging.INFO, SECRET)


@pytest.mark.parametrize(
    "plant",
    [
        plant_in_message,
        plant_in_field,
        plant_in_exception,
        plant_in_object,
        plant_in_url,
        plant_in_library,
        plant_in_event_name,
    ],
)
def test_a_planted_secret_never_appears(output: io.StringIO, plant: Any) -> None:
    plant()
    assert len(lines(output)) == 1
    text = output.getvalue()
    for form in (SECRET, json.dumps(SECRET)[1:-1], quote(SECRET, safe=""), repr(SECRET)[1:-1], "pl4nted"):
        assert form not in text
    assert "[removed]" in text


@pytest.mark.parametrize(
    "name",
    ["password", "api_key", "APCA-API-SECRET-KEY", "accessToken", "Authorization", "Set-Cookie", "totp_code"],
)
def test_unregistered_secrets_are_removed_by_field_name(output: io.StringIO, name: str) -> None:
    log_event(LOGGER, logging.INFO, "x", headers={name: "abc123"}, **{name: "abc123"})
    assert "abc123" not in output.getvalue()


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer abc.def123",
        "postgresql://user:abc.def123@host/db",
        "password=abc.def123 host=x",
        '{"api_key": "abc.def123"}',
    ],
)
def test_unregistered_secrets_are_removed_by_shape(output: io.StringIO, text: str) -> None:
    LOGGER.info(text)
    assert "abc.def123" not in output.getvalue()


def test_account_numbers_are_shortened(output: io.StringIO) -> None:
    log_event(LOGGER, logging.INFO, "x", account_number="123456789")
    LOGGER.info("account DU1234567 is ready")
    first, second = lines(output)
    assert first["account_number"] == "...6789"
    assert second["event"] == "account ...4567 is ready"


def test_an_app_error_adds_its_code(output: io.StringIO) -> None:
    try:
        raise InputError("wrong")
    except InputError:
        LOGGER.exception("failed")
    line = lines(output)[0]
    assert line["error_code"] == "INPUT_INVALID"
    assert "Traceback" in line["error"]


def test_fields_cannot_replace_the_standard_ones(output: io.StringIO) -> None:
    log_event(LOGGER, logging.INFO, "x", mode="live", code_version="9")
    assert (lines(output)[0]["mode"], lines(output)[0]["code_version"]) == ("paper", "1.2.3")
