from quantdesk.core.errors import InputError, ResearchError


class FeatureError(InputError):
    """The question or the data does not fit."""


class FutureDataError(ResearchError):
    """Something would use data from after the chosen moment."""
