"""Exact amounts. Money is always Decimal; float is refused, never converted."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum

from quantdesk.core.errors import InputError

CENT = Decimal("0.01")


class InvalidAmountError(InputError, ValueError):
    """The value is not an exact, finite number."""


class CurrencyMismatchError(InputError, ValueError):
    """Two currencies were mixed without a conversion."""


class Currency(StrEnum):
    USD = "USD"
    INR = "INR"


def to_decimal(value: object) -> Decimal:
    """Accept Decimal, int or text. A float has already lost accuracy, so it is refused."""
    if isinstance(value, bool) or not isinstance(value, Decimal | int | str):
        raise InvalidAmountError(f"{type(value).__name__} is not an exact number; use Decimal, int or text")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise InvalidAmountError("the text is not a number") from None
    if not number.is_finite():
        raise InvalidAmountError("the number must be finite")
    return number


@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: Currency

    def __init__(self, amount: Decimal | int | str, currency: Currency) -> None:
        object.__setattr__(self, "amount", to_decimal(amount))
        object.__setattr__(self, "currency", Currency(currency))

    def _same(self, other: "Money") -> Decimal:
        if self.currency is not other.currency:
            raise CurrencyMismatchError(f"cannot combine {self.currency} with {other.currency}")
        return other.amount

    def __add__(self, other: "Money") -> "Money":
        return Money(self.amount + self._same(other), self.currency)

    def __sub__(self, other: "Money") -> "Money":
        return Money(self.amount - self._same(other), self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    def __mul__(self, factor: Decimal | int) -> "Money":
        return Money(self.amount * to_decimal(factor), self.currency)

    def __lt__(self, other: "Money") -> bool:
        return self.amount < self._same(other)

    def __le__(self, other: "Money") -> bool:
        return self.amount <= self._same(other)

    def rounded(self) -> "Money":
        """Round to the cent; halves move away from zero."""
        return Money(self.amount.quantize(CENT, rounding=ROUND_HALF_UP), self.currency)
