"""Event bus port, and the version used inside one process."""

from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from quantdesk.core.events import Event

type Handler[E: Event] = Callable[[E], Awaitable[None]]


class EventBus(Protocol):
    """Delivery is at least once, so every handler has a name and must accept a repeat."""

    async def publish(self, event: Event) -> None: ...
    def subscribe[E: Event](self, handler_name: str, event_type: type[E], handler: Handler[E]) -> None: ...


@dataclass
class _Subscription:
    name: str
    event_type: type[Event]
    handler: Handler[Event]
    seen: OrderedDict[UUID, None] = field(default_factory=OrderedDict)


class InMemoryBus:
    """Calls handlers at once, in the order they subscribed. Remembers a limited number of event IDs."""

    def __init__(self, remembered_events: int = 100_000) -> None:
        self._limit = remembered_events
        self._subscriptions: list[_Subscription] = []

    def subscribe[E: Event](self, handler_name: str, event_type: type[E], handler: Handler[E]) -> None:
        if any(s.name == handler_name and s.event_type is event_type for s in self._subscriptions):
            raise ValueError(f"handler {handler_name} already receives {event_type.name}")
        self._subscriptions.append(_Subscription(handler_name, event_type, handler))  # type: ignore[arg-type]

    async def publish(self, event: Event) -> None:
        """One failing handler does not stop the others. Failures are raised together at the end."""
        failures: list[Exception] = []
        for subscription in self._subscriptions:
            if type(event) is not subscription.event_type or event.event_id in subscription.seen:
                continue
            try:
                await subscription.handler(event)
            except Exception as error:  # noqa: BLE001 - collected and raised below
                failures.append(error)
            else:
                self._remember(subscription, event.event_id)
        if failures:
            raise ExceptionGroup(f"handlers failed for {event.name}", failures)

    def _remember(self, subscription: _Subscription, event_id: UUID) -> None:
        subscription.seen[event_id] = None
        if len(subscription.seen) > self._limit:
            subscription.seen.popitem(last=False)
