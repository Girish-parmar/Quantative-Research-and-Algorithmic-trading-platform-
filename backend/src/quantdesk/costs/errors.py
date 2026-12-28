from quantdesk.core.errors import InputError


class CostError(InputError):
    """These costs cannot be worked out, or a price list has a mistake."""
