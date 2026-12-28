"""Price lists of brokers, and the costs that follow from them."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from quantdesk.core.domain import Side
from quantdesk.core.money import to_decimal
from quantdesk.instruments.models import Kind

type Exact = Annotated[Decimal, BeforeValidator(to_decimal), Field(ge=0)]
type Link = Annotated[str, StringConstraints(pattern=r"^https://")]


class Basis(StrEnum):
    """What the rate is multiplied by."""

    UNIT = "unit"
    """Each share or contract."""
    VALUE = "value"
    """The money that changes hands."""
    SHARE_EQUIVALENT = "share_equivalent"
    """Each share, and for an option the shares behind it."""


class Rounding(StrEnum):
    EACH_FEE_UP = "each_fee_up"
    """Each kind of fee is added up for the day, and then rounded up to a cent."""
    TOTAL = "total"
    """Only the total is rounded to a cent."""


class _Listed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CheapRate(_Listed):
    price: Exact
    """The rate counts for prices below this one."""
    rate: Exact


class Period(_Listed):
    start: date
    rate: Exact
    minimum: Exact | None = None
    maximum: Exact | None = None
    maximum_share: Exact | None = None
    """At most this share of the order's value. It wins over the minimum."""
    floor: Exact | None = None
    """Never less than this, whatever the other limits say."""
    below: tuple[CheapRate, ...] = ()

    def amount(self, units: Decimal, price: Decimal, value: Decimal) -> Decimal:
        rate = next((cheap.rate for cheap in self.below if price < cheap.price), self.rate)
        result = max(units * rate, self.minimum or Decimal(0))
        if self.maximum is not None:
            result = min(result, self.maximum)
        if self.maximum_share is not None:
            result = min(result, self.maximum_share * value)
        return max(result, self.floor or Decimal(0))


class Fee(_Listed):
    id: str
    name: str
    kinds: Annotated[tuple[Kind, ...], Field(min_length=1)]
    side: Side | None = None
    """None means buying and selling."""
    not_for: tuple[str, ...] = ()
    """Option roots with their own price list, which is not here."""
    basis: Basis = Basis.UNIT
    periods: tuple[Period, ...] = ()
    unverified: str = ""
    """Why the rate is not known."""
    source: Link
    also: tuple[Link, ...] = ()
    checked: date

    @model_validator(mode="after")
    def _known_or_not(self) -> Self:
        starts = [period.start for period in self.periods]
        if bool(starts) == bool(self.unverified) or starts != sorted(set(starts)):
            raise ValueError("a fee needs periods in time order, or a reason why it is not known")
        return self


class Tier(_Listed):
    above: Exact
    rate: Exact


class HoldingRate(_Listed):
    """Costs of a loan of money or shares."""

    days_in_year: Annotated[int, Field(ge=360, le=366)]
    tiers: tuple[Tier, ...] = ()
    round_lot: Annotated[int, Field(ge=1)] = 1
    source: Link
    checked: date
    unverified: str = ""


class Schedule(_Listed):
    broker: str
    rounding: Rounding
    fees: tuple[Fee, ...]
    margin: HoldingRate
    borrow: HoldingRate


@dataclass(frozen=True, slots=True)
class CostLine:
    fee: str
    name: str
    amount: Decimal
    """Exact. Only a total is rounded."""


@dataclass(frozen=True, slots=True)
class OrderCosts:
    broker: str
    lines: tuple[CostLine, ...]
    missing: tuple[str, ...]
    """Fees that will be charged but are not known, so the real costs are higher."""
    guessed: tuple[str, ...]
    """Fees whose rate was not checked for this day."""


@dataclass(frozen=True, slots=True)
class HoldingCost:
    amount: Decimal
    guessed: bool
