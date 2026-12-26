"""Typed settings: a TOML file, then QUANTDESK__SECTION__NAME variables. Unknown names stop startup."""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from quantdesk.core.domain import Mode
from quantdesk.core.errors import ErrorCode, SystemProblem

ENV_PREFIX = "QUANTDESK"
CONFIG_FILE_VARIABLE = "QUANTDESK_CONFIG_FILE"
DEFAULT_FILE = Path(__file__).resolve().parents[4] / "config" / "default.toml"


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


class RedisSettings(_Section):
    host: str
    port: int = Field(ge=1, le=65535)


class ApiSettings(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    max_request_bytes: int = Field(gt=0)
    requests_per_minute: int = Field(gt=0)
    allowed_origins: tuple[str, ...]


class LoggingSettings(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(_Section):
    trading: TradingSettings
    database: DatabaseSettings
    redis: RedisSettings
    api: ApiSettings
    logging: LoggingSettings


def _read_file(path: Path) -> dict[str, Any]:
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"settings file not found: {path}") from None
    except tomllib.TOMLDecodeError:
        raise ConfigError(f"settings file is not valid TOML: {path}") from None
    if "password" in values.get("database", {}):
        raise ConfigError("database.password must come from the environment, not from a file")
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
