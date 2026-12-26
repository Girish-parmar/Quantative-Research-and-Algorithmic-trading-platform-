"""Typed events. An event is a fact: it has an ID, a time and a trace ID, and never changes."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from quantdesk.core.clock import Clock
from quantdesk.core.errors import InputError
from quantdesk.core.ids import new_id


class UnknownEventError(InputError, LookupError):
    """No event type has this name."""


_TYPES: dict[str, type["Event"]] = {}


class Event(BaseModel):
    """Base class. Each subclass sets a unique `name`, which registers it."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: ClassVar[str] = ""
    event_id: UUID
    occurred_at: AwareDatetime
    trace_id: str

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if not cls.__dict__.get("name") or cls.name in _TYPES:
            raise ValueError(f"event name {cls.name!r} is empty or already used")
        _TYPES[cls.name] = cls

    @classmethod
    def create(cls, clock: Clock, trace_id: str, **fields: Any) -> Self:
        return cls.model_validate(
            {"event_id": new_id(), "occurred_at": clock.now(), "trace_id": trace_id, **fields}
        )

    def to_json(self) -> str:
        return self.model_dump_json()


def event_types() -> Mapping[str, type[Event]]:
    return MappingProxyType(_TYPES)


def event_from_json(name: str, text: str) -> Event:
    try:
        kind = _TYPES[name]
    except KeyError:
        raise UnknownEventError(name) from None
    return kind.model_validate_json(text)


class ProcessStarted(Event):
    name: ClassVar[str] = "system.process_started"
    process: str
    code_version: str
