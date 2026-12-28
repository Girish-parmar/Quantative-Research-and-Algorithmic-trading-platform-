"""Typed settings: a TOML file, then QUANTDESK__SECTION__NAME variables. Unknown names stop startup."""

import base64
import binascii
import tomllib
from collections.abc import Mapping
from decimal import Decimal
from ipaddress import ip_network
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from quantdesk.core.domain import Mode
from quantdesk.core.errors import ErrorCode, SystemProblem

ENV_PREFIX = "QUANTDESK"
CONFIG_FILE_VARIABLE = "QUANTDESK_CONFIG_FILE"
DEFAULT_FILE = Path(__file__).resolve().parents[4] / "config" / "default.toml"


_LIMITS_FILE = "risk_limits.toml"
_GATES_FILE = "gates.toml"
_LIMITS = {"order_limits", "risk_limits", "gates"}
_SECRETS = {"password", "admin_password", "master_key", "email_password", "telegram_token"}


class ConfigError(SystemProblem):
    """The settings are wrong. The message names the setting but never shows its value."""

    codes: ClassVar[tuple[ErrorCode, ...]] = (ErrorCode.SYSTEM_CONFIG,)


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TradingSettings(_Section):
    mode: Literal[Mode.BACKTEST, Mode.PAPER]
    live_enabled: bool

    @field_validator("live_enabled")
    @classmethod
    def _live_is_off(cls, value: bool) -> bool:
        if value:
            raise ValueError("live trading cannot be turned on here; it is the owner's decision in task T105")
        return value


class DatabaseSettings(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    name: str
    user: str
    password: SecretStr
    admin_user: str
    admin_password: SecretStr | None = None
    """Only the migration and backup processes receive this. The API never does."""


def _empty_means_none(value: SecretStr | None) -> SecretStr | None:
    """Docker Compose passes a value that was not set as empty text."""
    return value if value and value.get_secret_value() else None


_OptionalSecret = Annotated[SecretStr | None, AfterValidator(_empty_means_none)]


class RedisSettings(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    password: _OptionalSecret = None
    """Not needed on your own computer, where nobody else reaches it."""


class ApiSettings(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    max_request_bytes: int = Field(gt=0)
    requests_per_minute: int = Field(gt=0)
    allowed_origins: tuple[str, ...]
    web_server: str = ""
    """The private network of our own web server. Only from there the address of the caller is believed."""

    @field_validator("web_server")
    @classmethod
    def _is_private(cls, value: str) -> str:
        if value and not ip_network(value).is_private:
            raise ValueError("must be a private network, such as 172.30.90.0/28")
        return value

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _from_environment(cls, value: object) -> object:
        """The environment holds only text, so there the addresses are separated by commas."""
        return tuple(value.split(",")) if isinstance(value, str) else value


class SecuritySettings(_Section):
    master_key: SecretStr
    """32 bytes in base64. It encrypts stored secrets and is never saved in the database."""
    session_idle_minutes: int = Field(ge=1, le=240)
    session_hours: int = Field(ge=1, le=24)
    confirm_minutes: int = Field(ge=1, le=60)
    logins_per_minute: int = Field(ge=1, le=60)
    max_people: int = Field(ge=1, le=20)

    @field_validator("master_key")
    @classmethod
    def _is_32_bytes(cls, value: SecretStr) -> SecretStr:
        try:
            size = len(base64.b64decode(value.get_secret_value(), validate=True))
        except binascii.Error:
            size = 0
        if size != 32:
            raise ValueError("must be 32 random bytes in base64")
        return value


class NotificationSettings(_Section):
    """An empty host or a missing token turns that channel off."""

    email_host: str
    email_port: int = Field(ge=1, le=65535)
    email_user: str
    email_from: str
    email_password: _OptionalSecret = None
    telegram_token: _OptionalSecret = None


class OperationsSettings(_Section):
    backup_directory: Path
    backups_kept: int = Field(ge=1)
    min_free_disk: float = Field(gt=0, lt=1)
    time_server: str = ""
    """The clock is also compared with this one outside. Empty means that nothing outside is asked."""


class HistorySettings(_Section):
    directory: Path


class BrokerSettings(_Section):
    directory: Path
    alpaca: str
    ibkr: str


class LivePriceSettings(_Section):
    source: Literal["sample", "alpaca", "ibkr"]
    stock_feed: Literal["iex", "sip"]
    option_feed: Literal["indicative", "opra"]


class EmergencySettings(_Section):
    directory: Path


class OrderLimits(_Section):
    """Read from the owner's own file. Nothing else can set them."""

    max_order_value: Decimal = Field(gt=0, le=1)
    max_loss_per_trade: Decimal = Field(gt=0, le=1)
    max_price_distance: Decimal = Field(gt=0, le=1)
    max_price_age_seconds: int = Field(gt=0)
    max_share_of_daily_volume: Decimal = Field(gt=0, le=1)
    max_option_spread: Decimal = Field(gt=0, le=1)


class LiveLimits(_Section):
    enabled: bool
    require_approval_per_order: bool


class EligibilityLimits(_Section):
    options_confirmed: bool
    futures_confirmed: bool


class PortfolioLimits(_Section):
    max_position: Decimal = Field(gt=0, le=1)
    max_total_exposure: Decimal = Field(gt=0)
    max_futures_margin: Decimal = Field(gt=0, le=1)
    max_loss_in_10_percent_move: Decimal = Field(gt=0, le=1)
    allow_undefined_risk_options: bool


class LossLimits(_Section):
    max_daily_loss: Decimal = Field(gt=0, le=1)
    max_drawdown: Decimal = Field(gt=0, le=1)
    max_orders_per_minute: int = Field(gt=0)
    max_entries_per_strategy_per_day: int = Field(gt=0)


class RiskLimits(_Section):
    """The rest of the owner's file."""

    live: LiveLimits
    eligibility: EligibilityLimits
    portfolio: PortfolioLimits
    loss: LossLimits


class LoggingSettings(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


_Part = Annotated[Decimal, Field(ge=0, le=1)]


class ValidationMarks(_Section):
    min_closed_trades: int = Field(ge=1)
    min_t_statistic: Decimal = Field(ge=0)
    min_deflated_sharpe_probability: _Part
    max_overfitting_probability: _Part
    profitable_at_cost_multiple: Decimal = Field(ge=1, le=10)
    min_profitable_neighbours: _Part
    max_drawdown: _Part
    must_beat_benchmark_sharpe: bool


class RandomDataMarks(_Section):
    runs: int = Field(ge=1)
    max_false_pass_rate: _Part


class PaperMarks(_Section):
    min_trading_days: int = Field(ge=1)
    max_slippage_multiple: Decimal = Field(gt=0)
    max_unexplained_differences: int = Field(ge=0)


class Gates(_Section):
    """What a strategy has to show. Only the owner changes these."""

    validation: ValidationMarks
    random_data_test: RandomDataMarks
    paper: PaperMarks


class Settings(_Section):
    trading: TradingSettings
    database: DatabaseSettings
    redis: RedisSettings
    api: ApiSettings
    logging: LoggingSettings
    security: SecuritySettings
    notifications: NotificationSettings
    operations: OperationsSettings
    history: HistorySettings
    brokers: BrokerSettings
    emergency: EmergencySettings
    live_prices: LivePriceSettings
    order_limits: OrderLimits
    risk_limits: RiskLimits
    gates: Gates


def _read_file(path: Path) -> dict[str, Any]:
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except FileNotFoundError:
        raise ConfigError(f"settings file not found: {path}") from None
    except tomllib.TOMLDecodeError:
        raise ConfigError(f"settings file is not valid TOML: {path}") from None
    for section, entries in values.items():
        for name in _SECRETS & set(entries if isinstance(entries, dict) else ()):
            raise ConfigError(f"{section}.{name} must come from the environment, not from a file")
    return values


def _apply_environment(values: dict[str, Any], environment: Mapping[str, str]) -> None:
    for variable, value in environment.items():
        if not variable.startswith(ENV_PREFIX) or variable == CONFIG_FILE_VARIABLE:
            continue
        parts = variable.lower().split("__")
        if len(parts) != 3 or parts[0] != ENV_PREFIX.lower():
            raise ConfigError(f"unknown setting: {variable}")
        values.setdefault(parts[1], {})[parts[2]] = value


def load_settings(path: Path, environment: Mapping[str, str]) -> Settings:
    values = _read_file(path)
    _apply_environment(values, environment)
    if _LIMITS & set(values):
        raise ConfigError(f"limits can only be set in {_LIMITS_FILE} and {_GATES_FILE}")
    limits = _read_file(path.with_name(_LIMITS_FILE))
    values["order_limits"] = limits.pop("order", {})
    values["risk_limits"] = limits
    values["gates"] = _read_file(path.with_name(_GATES_FILE))
    try:
        return Settings.model_validate(values)
    except ValidationError as error:
        problems = [
            f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
            for item in error.errors(include_input=False, include_context=False, include_url=False)
        ]
    raise ConfigError("; ".join(problems))


def settings_from_environment(environment: Mapping[str, str]) -> Settings:
    """Use the file named by QUANTDESK_CONFIG_FILE, or the one in this project."""
    return load_settings(Path(environment.get(CONFIG_FILE_VARIABLE, DEFAULT_FILE)), environment)
