from quantdesk.core.errors import RiskError


class RiskRefusedError(RiskError):
    """The order may not be sent."""


class UnknownValueError(Exception):
    """A rule needs a number that is missing or impossible, so the order is refused."""
