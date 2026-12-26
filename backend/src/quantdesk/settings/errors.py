"""Errors of the settings module."""

from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError


class UnknownSettingError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)


class SettingValueError(InputError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.PARAM_OUT_OF_RANGE,)
