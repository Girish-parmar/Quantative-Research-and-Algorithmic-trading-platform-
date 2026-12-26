"""Collects every logged error, grouped by cause, so a repeat adds to a count instead of a new line."""

import hashlib
import logging
from dataclasses import dataclass, replace
from pathlib import PurePath
from threading import Lock
from types import TracebackType

from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.logging import clean_text, current_trace_id
from quantdesk.notifications.models import Severity

_MAX_GROUPS = 200
_MAX_MESSAGE = 500
_MAX_PLACE = 200
_PACKAGE = "quantdesk"

_CRITICAL = {ErrorCode.LEDGER_MISMATCH, ErrorCode.ORDER_UNKNOWN, ErrorCode.PROCESS_STOPPED}
_MEDIUM_FAMILIES = ("INPUT_", "PARAM_", "ACCESS_", "LOGIN_", "MODEL_", "LOOK_", "HOLDOUT_")


def severity_of(code: ErrorCode) -> Severity:
    """Money, positions and stopped processes first. Whatever is not known to be small counts as high."""
    if code in _CRITICAL:
        return Severity.CRITICAL
    return Severity.MEDIUM if code.startswith(_MEDIUM_FAMILIES) else Severity.HIGH


@dataclass(frozen=True, slots=True)
class Occurrences:
    """The same problem, seen `count` times since the last save."""

    code: ErrorCode
    place: str
    message: str
    trace_id: str | None
    count: int = 1

    @property
    def fingerprint(self) -> str:
        """Without the message, because that often holds a changing number."""
        return hashlib.sha256(f"{self.code}|{self.place}".encode()).hexdigest()


class ErrorCollector(logging.Handler):
    """A log handler. It only remembers; `take` hands over what is waiting to be saved."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self._groups: dict[str, Occurrences] = {}
        self._groups_lock = Lock()

    def emit(self, record: logging.LogRecord) -> None:
        error = record.exc_info[1] if record.exc_info else None
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        code = error.code if isinstance(error, AppError) else ErrorCode.SYSTEM_UNEXPECTED
        place, message = f"{record.name}: {record.getMessage()}", record.getMessage()
        if error is not None:
            place = f"{type(error).__name__} in {_place(error.__traceback__) or record.name}"
            message = str(error) or type(error).__name__
        self.add(Occurrences(code, place, message, current_trace_id()))

    def add(self, item: Occurrences) -> None:
        item = replace(
            item, place=clean_text(item.place)[:_MAX_PLACE], message=clean_text(item.message)[:_MAX_MESSAGE]
        )
        with self._groups_lock:
            self._merge(item)

    def take(self) -> list[Occurrences]:
        with self._groups_lock:
            groups, self._groups = self._groups, {}
        return list(groups.values())

    def put_back(self, items: list[Occurrences]) -> None:
        """For errors that could not be saved."""
        with self._groups_lock:
            newer, self._groups = self._groups, {}
            for item in [*items, *newer.values()]:
                self._merge(item)

    def _merge(self, item: Occurrences) -> None:
        if item.fingerprint not in self._groups and len(self._groups) >= _MAX_GROUPS:
            text = "Too many different errors at once. The log has the details."
            item = replace(item, code=ErrorCode.SYSTEM_UNEXPECTED, place="many places", message=text)
        known = self._groups.get(item.fingerprint)
        self._groups[item.fingerprint] = replace(item, count=item.count + (known.count if known else 0))


def _place(trace: TracebackType | None) -> str:
    """The deepest function of this application, without a line number, which changes with each edit."""
    found = ""
    while trace is not None:
        code = trace.tb_frame.f_code
        parts = PurePath(code.co_filename).parts
        if _PACKAGE in parts:
            found = f"{'/'.join(parts[parts.index(_PACKAGE) + 1 :])}:{code.co_name}"
        trace = trace.tb_next
    return found
