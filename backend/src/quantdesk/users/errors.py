"""Errors of the users module."""

from quantdesk.core.errors import InputError


class ProfileError(InputError):
    """A profile has an impossible value."""
