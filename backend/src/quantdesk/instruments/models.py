"""Instruments. Each one is valid for a period, so the past keeps its own contracts and names."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo

from quantdesk.instruments.errors import InstrumentError

_NEW_YORK = ZoneInfo("America/New_York")
_OPTION_NAME = re.compile(r"([A-Z]{1,5}[0-9]?) *([0-9]{6})([CP])([0-9]{8})")
_OPTION_ROOT = re.compile(r"[A-Z]{1,5}[0-9]?")
_MAX_STRIKE = Decimal("99999.999")


class Kind(StrEnum):
    SHARE = "share"
    ETF = "etf"
    OPTION = "option"
    FUTURE = "future"


class Right(StrEnum):
    CALL = "C"
    PUT = "P"


class Source(StrEnum):
    """Whose name for an instrument it is."""

    OWN = "own"
    ALPACA = "alpaca"
    IBKR = "ibkr"
    """Interactive Brokers' contract number, because its text symbols are not unique."""


@dataclass(frozen=True, slots=True)
class OptionName:
    """The standard US option symbol: root, expiry, call or put, and strike in thousandths.

    A root that ends in a digit, such as AAPL1, marks an adjusted contract.
    """

    root: str
    expiry: date
    right: Right
    strike: Decimal

    def __post_init__(self) -> None:
        exact = self.strike * 1000 == int(self.strike * 1000)
        if not _OPTION_ROOT.fullmatch(self.root) or not exact or not 0 < self.strike <= _MAX_STRIKE:
            raise InstrumentError("These option details cannot be written as a standard symbol.")

    @classmethod
    def parse(cls, text: str) -> "OptionName":
        match = _OPTION_NAME.fullmatch(text)
        if match is None:
            raise InstrumentError("This is not a standard option symbol.")
        root, day, right, strike = match.groups()
        try:
            expiry = date(2000 + int(day[:2]), int(day[2:4]), int(day[4:]))
        except ValueError:
            raise InstrumentError("This option symbol has an impossible date.") from None
        return cls(root, expiry, Right(right), Decimal(strike) / 1000)

    @property
    def _rest(self) -> str:
        return f"{self.expiry:%y%m%d}{self.right}{int(self.strike * 1000):08}"

    @property
    def compact(self) -> str:
        """As Alpaca writes it."""
        return self.root + self._rest

    @property
    def padded(self) -> str:
        """The 21-character form of the clearing house."""
        return self.root.ljust(6) + self._rest


@dataclass(frozen=True, slots=True)
class Instrument:
    id: UUID
    kind: Kind
    symbol: str
    """Our own name. An option uses its standard symbol; a future starts with a slash."""
    exchange: str
    currency: str
    multiplier: Decimal
    tick_size: Decimal
    valid_from: datetime
    valid_to: datetime | None = None
    underlying_id: UUID | None = None
    expiry: date | None = None
    strike: Decimal | None = None
    right: Right | None = None
    adjusted: bool = False
    """The contract was changed by a split or similar, so it delivers something unusual."""
    replaces_id: UUID | None = None

    def __post_init__(self) -> None:
        self._require(bool(self.symbol and self.exchange), "symbol and exchange are needed")
        self._require(self.multiplier > 0 and self.tick_size > 0, "multiplier and tick must be above zero")
        self._require(self.valid_from.utcoffset() is not None, "valid_from needs a time zone")
        self._require(self.valid_to is None or self.valid_to > self.valid_from, "the valid period is empty")
        self._require(
            (self.kind is Kind.FUTURE) == self.symbol.startswith("/"), "only a future starts with a slash"
        )
        has_expiry = self.kind in {Kind.OPTION, Kind.FUTURE}
        self._require(has_expiry == (self.expiry is not None), "an option or future needs an expiry")
        details = [self.strike, self.right] + ([self.underlying_id] if self.kind is Kind.OPTION else [])
        is_option = self.kind is Kind.OPTION
        self._require(all((item is not None) == is_option for item in details), "option details do not fit")
        if is_option:
            self._check_option_name()

    def _check_option_name(self) -> None:
        name = OptionName.parse(self.symbol)
        same = (name.expiry, name.right, name.strike) == (self.expiry, self.right, self.strike)
        self._require(same and name.compact == self.symbol, "the option symbol does not match its details")

    def _require(self, condition: bool, problem: str) -> None:
        if not condition:
            raise InstrumentError(f"{self.symbol or 'This instrument'}: {problem}.")

    def is_valid(self, as_of: datetime) -> bool:
        return self.valid_from <= as_of and (self.valid_to is None or as_of < self.valid_to)

    def is_expired(self, as_of: datetime) -> bool:
        """True from the day after the expiry date in New York. Trading may stop earlier that day."""
        return self.expiry is not None and as_of.astimezone(_NEW_YORK).date() > self.expiry
