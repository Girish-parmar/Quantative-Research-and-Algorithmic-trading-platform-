import pytest

from quantdesk.settings.errors import SettingValueError, UnknownSettingError
from quantdesk.settings.models import DEFINITIONS, Kind, Scope, SettingDefinition, definition


def test_every_default_is_valid_and_every_name_unique() -> None:
    assert len({d.key for d in DEFINITIONS}) == len(DEFINITIONS)
    for item in DEFINITIONS:
        assert item.check(item.default) == item.default
        assert item.description


def test_no_setting_can_turn_on_live_trading_or_change_a_limit() -> None:
    for item in DEFINITIONS:
        assert not any(word in item.key for word in ("live", "limit", "eligib", "gate", "password", "token"))


def test_unknown_setting() -> None:
    with pytest.raises(UnknownSettingError):
        definition("no.such")


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("display.currency", "EUR"),
        ("display.currency", 1),
        ("display.time_zone", "Mars/Base"),
        ("display.time_zone", "../../etc/passwd"),
        ("notifications.quiet_start", "25:00"),
        ("notifications.quiet_start", "7"),
        ("notifications.email", "nobody"),
        ("notifications.email", "a@b.c\nBcc: x@y.z"),
        ("notifications.telegram_chat", "abc"),
        ("orders.allow_market_orders", "yes"),
        ("orders.allow_market_orders", 1),
        ("orders.allow_market_orders", None),
    ],
)
def test_bad_values_are_refused(key: str, bad: object) -> None:
    with pytest.raises(SettingValueError, match=key):
        definition(key).check(bad)


def test_market_orders_are_off_and_need_the_owner() -> None:
    item = definition("orders.allow_market_orders")
    assert item.default is False
    assert item.scope is Scope.SYSTEM


def test_a_definition_with_a_bad_default_is_refused() -> None:
    with pytest.raises(SettingValueError):
        SettingDefinition("x.y", Kind.TIME, "never", Scope.USER, "text")
