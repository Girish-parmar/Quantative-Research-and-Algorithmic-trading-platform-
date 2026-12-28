import base64
import shutil
from pathlib import Path

import pytest

from quantdesk.core.config import ConfigError, load_settings, settings_from_environment
from quantdesk.core.domain import Mode

DEFAULT = Path(__file__).resolve().parents[4] / "config/default.toml"
LIMITS = DEFAULT.with_name("risk_limits.toml")
GATES = DEFAULT.with_name("gates.toml")
SECRET = "planted-secret-value"  # noqa: S105
KEY = base64.b64encode(bytes(range(32))).decode()
ENV = {"QUANTDESK__DATABASE__PASSWORD": SECRET, "QUANTDESK__SECURITY__MASTER_KEY": KEY}


def changed(tmp_path: Path, old: str, new: str) -> Path:
    text = DEFAULT.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "config.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    shutil.copy(LIMITS, tmp_path)
    shutil.copy(GATES, tmp_path)
    return path


def test_defaults_are_safe() -> None:
    settings = load_settings(DEFAULT, ENV)
    assert settings.trading.mode is Mode.PAPER
    assert settings.trading.live_enabled is False
    assert settings.api.host == "127.0.0.1"


@pytest.mark.parametrize("new", ["[trading]\nsurprise = 1", "[surprise]\nx = 1\n[trading]"])
def test_an_unknown_setting_in_the_file_stops_startup(tmp_path: Path, new: str) -> None:
    with pytest.raises(ConfigError, match="surprise"):
        load_settings(changed(tmp_path, "[trading]", new), ENV)


@pytest.mark.parametrize(
    "name", ["QUANTDESK__API__PROT", "QUANTDESK__NOPE__X", "QUANTDESK_API_PORT", "QUANTDESK__API"]
)
def test_an_unknown_environment_setting_stops_startup(name: str) -> None:
    with pytest.raises(ConfigError):
        load_settings(DEFAULT, ENV | {name: "1"})


def test_environment_replaces_the_file() -> None:
    assert load_settings(DEFAULT, ENV | {"QUANTDESK__API__PORT": "9000"}).api.port == 9000


@pytest.mark.parametrize(
    "change", [("live_enabled = false", "live_enabled = true"), ('mode = "paper"', 'mode = "live"')]
)
def test_live_trading_cannot_be_turned_on(tmp_path: Path, change: tuple[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_settings(changed(tmp_path, *change), ENV)


def test_the_allowed_addresses_can_come_from_the_environment() -> None:
    value = "https://one.example,https://two.example"
    settings = settings_from_environment(ENV | {"QUANTDESK__API__ALLOWED_ORIGINS": value})
    assert settings.api.allowed_origins == ("https://one.example", "https://two.example")


def test_live_trading_cannot_be_turned_on_from_the_environment() -> None:
    for extra in ({"QUANTDESK__TRADING__LIVE_ENABLED": "true"}, {"QUANTDESK__TRADING__MODE": "live"}):
        with pytest.raises(ConfigError):
            load_settings(DEFAULT, ENV | extra)


def test_missing_file_bad_file_and_missing_password(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / "none.toml", ENV)
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_settings(changed(tmp_path, "[trading]", "[trading"), ENV)
    with pytest.raises(ConfigError, match="password"):
        load_settings(DEFAULT, {})


def test_a_password_in_the_file_is_refused(tmp_path: Path) -> None:
    path = changed(tmp_path, "[database]", f'[database]\npassword = "{SECRET}"')
    with pytest.raises(ConfigError, match="environment") as caught:
        load_settings(path, ENV)
    assert SECRET not in str(caught.value)


def test_the_password_is_never_shown() -> None:
    settings = load_settings(DEFAULT, ENV)
    assert SECRET not in repr(settings) + str(settings) + settings.model_dump_json()
    with pytest.raises(ConfigError) as caught:
        load_settings(DEFAULT, ENV | {"QUANTDESK__API__PORT": SECRET})
    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None


def test_the_settings_file_can_be_chosen(tmp_path: Path) -> None:
    path = changed(tmp_path, "port = 8000", "port = 8001")
    assert settings_from_environment(ENV).api.port == 8000
    assert settings_from_environment(ENV | {"QUANTDESK_CONFIG_FILE": str(path)}).api.port == 8001


@pytest.mark.parametrize("key", ["", "short", "!" * 44, base64.b64encode(b"x" * 31).decode()])
def test_a_weak_master_key_is_refused_and_not_shown(key: str) -> None:
    with pytest.raises(ConfigError, match="master_key") as caught:
        load_settings(DEFAULT, ENV | {"QUANTDESK__SECURITY__MASTER_KEY": key})
    assert not key or key not in str(caught.value)


def test_the_owner_password_is_optional_and_hidden() -> None:
    assert load_settings(DEFAULT, ENV).database.admin_password is None
    settings = load_settings(DEFAULT, ENV | {"QUANTDESK__DATABASE__ADMIN_PASSWORD": SECRET})
    assert SECRET not in repr(settings)


def test_the_limits_come_only_from_the_owners_file(tmp_path: Path) -> None:
    risk = load_settings(DEFAULT, ENV).risk_limits
    assert (risk.live.enabled, risk.eligibility.options_confirmed) == (False, False)
    assert (str(risk.portfolio.max_position), str(risk.loss.max_daily_loss)) == ("0.10", "0.02")
    limits = load_settings(DEFAULT, ENV).order_limits
    assert (limits.max_price_age_seconds, str(limits.max_option_spread)) == (5, "0.10")
    with pytest.raises(ConfigError, match="risk_limits"):
        load_settings(DEFAULT, ENV | {"QUANTDESK__ORDER_LIMITS__MAX_PRICE_AGE_SECONDS": "600"})
    with pytest.raises(ConfigError, match="risk_limits"):
        load_settings(changed(tmp_path, "[trading]", "[risk_limits.live]\nenabled = true\n[trading]"), ENV)
    with pytest.raises(ConfigError, match="risk_limits"):
        load_settings(
            changed(tmp_path, "[trading]", "[order_limits]\nmax_price_age_seconds = 600\n[trading]"), ENV
        )
    path = changed(tmp_path, "[trading]", "[trading]")
    path.with_name("risk_limits.toml").unlink()
    with pytest.raises(ConfigError, match="not found"):
        load_settings(path, ENV)


def test_a_password_for_redis_and_the_address_of_the_web_server_are_for_the_cloud() -> None:
    here = settings_from_environment(ENV | {"QUANTDESK__REDIS__PASSWORD": ""})
    assert (here.redis.password, here.api.web_server, here.operations.time_server) == (None, "", "")
    names = {"REDIS__PASSWORD": "a word", "API__WEB_SERVER": "172.30.90.0/28"}
    cloud = settings_from_environment(ENV | {f"QUANTDESK__{name}": value for name, value in names.items()})
    assert cloud.redis.password is not None
    assert cloud.redis.password.get_secret_value() == "a word"
    assert cloud.api.web_server == "172.30.90.0/28"


@pytest.mark.parametrize("wide", ["*", "0.0.0.0/0", "::/0", "web", "8.8.8.0/24"])
def test_only_a_private_web_server_is_believed(wide: str) -> None:
    """Otherwise anybody could write a made-up address into a request."""
    with pytest.raises(ConfigError):
        settings_from_environment(ENV | {"QUANTDESK__API__WEB_SERVER": wide})
