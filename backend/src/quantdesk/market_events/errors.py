"""Errors of the market events module."""

from typing import ClassVar

from quantdesk.core.errors import DataError, ErrorCode, InputError


class EventError(InputError):
    """The event is incomplete, or its times contradict each other."""


class EventNotFoundError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)


class CalendarError(InputError):
    """The exchange has not published these trading days, or we have not checked them."""


class FeedError(DataError):
    """The list of halts could not be read. This never means that there are no halts."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.DATA_GAP,)
