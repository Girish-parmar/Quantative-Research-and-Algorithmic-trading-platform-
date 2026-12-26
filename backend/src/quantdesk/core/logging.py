"""JSON logs with a trace ID. Secrets are removed before a line is written."""

import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO
from urllib.parse import quote, quote_plus

from quantdesk.core.errors import AppError

REMOVED = "[removed]"

_SECRET_NAME = (
    r"pass(?:word|wd|phrase)|secret|token|api[-_ ]?key|authorization|cookie|credential|private[-_ ]?key|totp"  # noqa: S105
)
_SECRET_FIELD = re.compile(_SECRET_NAME, re.IGNORECASE)
_SHAPES = (
    (re.compile(r"\b(?:bearer|basic)\s+[^\s\"',]+", re.IGNORECASE), REMOVED),
    (re.compile(r"(://[^/\s:@]*:)[^\s]+@"), rf"\1{REMOVED}@"),
    (
        re.compile(rf"((?:{_SECRET_NAME})[\w-]*[\"']?\s*[=:]\s*[\"']?)[^\s\"',;}}]+", re.IGNORECASE),
        rf"\1{REMOVED}",
    ),
    (re.compile(r"\b(?:D?[UF])\d{2,5}(\d{4})\b"), r"...\1"),  # Interactive Brokers account numbers
)

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)
_secrets: set[str] = set()


def register_secret(value: str) -> None:
    """Call this as soon as a secret is loaded. It is then removed from every log line."""
    if value:
        _secrets.update({value, quote(value), quote(value, safe=""), quote_plus(value)})
        _secrets.update({json.dumps(value)[1:-1], repr(value)[1:-1]})


def forget_secrets() -> None:
    _secrets.clear()


def current_trace_id() -> str | None:
    return _trace_id.get()


@contextmanager
def trace_context(trace_id: str) -> Iterator[None]:
    token = _trace_id.set(trace_id)
    try:
        yield
    finally:
        _trace_id.reset(token)


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    logger.log(level, "%s", event, extra={"fields": fields})


def clean_text(text: str) -> str:
    """Remove registered secrets, and anything that looks like one."""
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, REMOVED)
    for pattern, replacement in _SHAPES:
        text = pattern.sub(replacement, text)
    return text


def _clean_field(name: str, value: Any) -> Any:
    if _SECRET_FIELD.search(name):
        return REMOVED
    if name == "account_number":
        return f"...{str(value)[-4:]}"
    return _clean(value)


def _clean(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {clean_text(str(name)): _clean_field(str(name), item) for name, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_clean(item) for item in value]
    return clean_text(str(value))


class JsonFormatter(logging.Formatter):
    def __init__(self, code_version: str, mode: str) -> None:
        super().__init__()
        self._process = {"mode": mode, "code_version": code_version}

    def format(self, record: logging.LogRecord) -> str:
        line = _clean(getattr(record, "fields", {}))
        if record.exc_info:
            line["error"] = clean_text(self.formatException(record.exc_info))
            if isinstance(record.exc_info[1], AppError):
                line["error_code"] = record.exc_info[1].code
        line |= {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "module": record.name,
            "event": clean_text(record.getMessage()),
            "trace_id": current_trace_id(),
            **self._process,
        }
        return json.dumps(line, ensure_ascii=False)


def configure_logging(level: str, *, code_version: str, mode: str, stream: TextIO | None = None) -> None:
    """Send every log line, including those of libraries, through the one safe format."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(code_version, mode))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
