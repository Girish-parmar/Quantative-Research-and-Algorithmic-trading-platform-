"""Errors of the parameters module."""

from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class ParameterError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.PARAM_OUT_OF_RANGE, ErrorCode.INPUT_NOT_FOUND)


class FormulaError(InputError):
    """The formula has a mistake, or it has no answer for these values."""
