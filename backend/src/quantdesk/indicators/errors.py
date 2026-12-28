from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, ResearchError


class IndicatorError(InputError):
    """The indicator, its name or its parameters are not right."""


class IndicatorNotFoundError(IndicatorError):
    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.INPUT_NOT_FOUND,)


class CustomCodeError(IndicatorError):
    """The user's own code has a mistake, was stopped, or tried something that is not allowed."""


class LookAheadError(ResearchError):
    """A value changes when later prices are added, so it could not have been known then."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.LOOK_AHEAD,)
