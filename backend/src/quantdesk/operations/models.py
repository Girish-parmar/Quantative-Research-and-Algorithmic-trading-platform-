"""What the system health page shows."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from quantdesk.core.errors import ErrorCode
from quantdesk.notifications.models import Severity

PROCESSES = ("api", "scheduler", "marketdata", "trader", "watchdog", "research")
"""Processes that must always run. Each new one is added here."""


@dataclass(frozen=True, slots=True)
class HealthItem:
    name: str
    detail: str
    code: ErrorCode | None = None
    """Empty when there is no problem."""

    @property
    def ok(self) -> bool:
        return self.code is None


@dataclass(frozen=True, slots=True)
class ProcessState:
    name: str
    version: str
    last_beat_at: datetime | None
    running: bool


@dataclass(frozen=True, slots=True)
class HealthReport:
    ok: bool
    items: list[HealthItem]
    processes: list[ProcessState]
    versions: dict[str, str]


@dataclass(frozen=True, slots=True)
class ErrorGroup:
    fingerprint: str
    code: str
    place: str
    message: str
    severity: Severity
    count: int
    first_seen: datetime
    last_seen: datetime
    trace_id: str | None


@dataclass(frozen=True, slots=True)
class BackupRecord:
    id: UUID
    file: str
    size: int
    rows: int
    sha256: str
    created_at: datetime
