from typing import ClassVar

from quantdesk.core.errors import ErrorCode, InputError, ModelError, ResearchError


class ModelInputError(InputError):
    """This model does not exist, or it cannot be made in this way."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (
        ErrorCode.INPUT_INVALID,
        ErrorCode.INPUT_NOT_FOUND,
        ErrorCode.INPUT_WRONG_STATE,
    )


class BrokenModelError(ModelError):
    """A saved model that cannot be used. It gives no signal."""


class LeakError(ResearchError):
    """The model would learn from something that it must not know."""
