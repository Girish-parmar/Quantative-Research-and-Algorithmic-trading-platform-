"""Errors of the operations module."""

from quantdesk.core.errors import SystemProblem


class BackupError(SystemProblem):
    """The backup was not made, or could not be read back."""
