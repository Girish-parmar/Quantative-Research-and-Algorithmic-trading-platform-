"""Every setting that exists. Risk limits and live trading are deliberately not settings."""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID
from zoneinfo import available_timezones

from quantdesk.settings.errors import SettingValueError, UnknownSettingError

type SettingValue = str | bool


class Scope(StrEnum):
    USER = "user"
    SYSTEM = "system"


class Kind(StrEnum):
    SWITCH = "switch"
    CHOICE = "choice"
    TIME = "time"
    TIME_ZONE = "time_zone"
    EMAIL = "email"
    CHAT = "chat"


_PATTERNS = {
    Kind.TIME: re.compile(r"([01]\d|2[0-3]):[0-5]\d"),
    Kind.EMAIL: re.compile(r"([^@\s,;<>\"]+@[^@\s,;<>\"]+\.[A-Za-z0-9-]+)?"),
    Kind.CHAT: re.compile(r"(-?\d{1,20})?"),
}


@dataclass(frozen=True, slots=True)
class SettingDefinition:
    key: str
    kind: Kind
    default: SettingValue
    scope: Scope
    description: str
    choices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.check(self.default)

    def check(self, value: object) -> SettingValue:
        if self.kind is Kind.SWITCH:
            if isinstance(value, bool):
                return value
        elif isinstance(value, str) and self._text_is_valid(value):
            return value
        raise SettingValueError(f"This is not a valid value for {self.key}.", action=self.description)

    def _text_is_valid(self, value: str) -> bool:
        if self.kind is Kind.CHOICE:
            return value in self.choices
        if self.kind is Kind.TIME_ZONE:
            return value in available_timezones()
        return _PATTERNS[self.kind].fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class SettingChange:
    key: str
    changed_by: UUID
    changed_at: datetime
    old_value: SettingValue
    new_value: SettingValue


_USER, _SYSTEM = Scope.USER, Scope.SYSTEM
DEFINITIONS = (
    SettingDefinition(
        "display.currency",
        Kind.CHOICE,
        "USD",
        _USER,
        "Currency shown on screens: USD or INR.",
        ("USD", "INR"),
    ),
    SettingDefinition(
        "display.time_zone",
        Kind.TIME_ZONE,
        "America/New_York",
        _USER,
        "Usually that of the stock market: America/New_York.",
    ),
    SettingDefinition("notifications.quiet_start", Kind.TIME, "22:00", _USER, "Quiet hours begin, as HH:MM."),
    SettingDefinition(
        "notifications.quiet_end",
        Kind.TIME,
        "07:00",
        _USER,
        "Quiet hours end, as HH:MM. Same as begin means none.",
    ),
    SettingDefinition(
        "notifications.email", Kind.EMAIL, "", _USER, "Email address for alerts. Empty means off."
    ),
    SettingDefinition(
        "notifications.telegram_chat",
        Kind.CHAT,
        "",
        _USER,
        "Telegram chat number for alerts. Empty means off.",
    ),
    SettingDefinition(
        "orders.allow_market_orders", Kind.SWITCH, False, _SYSTEM, "On or off. Limit orders are safer."
    ),
)
_BY_KEY = {item.key: item for item in DEFINITIONS}


def definition(key: str) -> SettingDefinition:
    try:
        return _BY_KEY[key]
    except KeyError:
        raise UnknownSettingError("There is no setting with this name.") from None
