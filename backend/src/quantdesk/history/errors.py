"""Errors of the history module."""

from typing import ClassVar

from quantdesk.core.errors import DataError, ErrorCode, InputError


class BadFileError(InputError):
    """The file cannot be read with certainty. Nothing is guessed."""


class HistoryError(InputError):
    """The question or the data does not fit this instrument."""


class BadDataError(DataError):
    """The checks found a problem. The data is kept aside and never used."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.DATA_BAD_PRICE,)


class ChangedFileError(DataError):
    """A saved file is missing or is not what was saved."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.DATA_BAD_PRICE,)


class NoHistoryError(DataError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.DATA_GAP,)


class DownloadNotFoundError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)
