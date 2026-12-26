"""Event bus for several processes, using one Redis stream.

Each handler name is a consumer group, so it receives every event. Processes that share a handler
name share its work. An event is confirmed only after its handler succeeds; otherwise it is
delivered again after `retry_after`.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from quantdesk.core.bus import Handler
from quantdesk.core.events import Event, event_from_json
from quantdesk.core.ids import new_id

STREAM = "quantdesk:events"

type _Message = tuple[str, dict[str, str]]


@dataclass(frozen=True)
class _Subscription:
    group: str
    event_type: type[Event]
    handler: Handler[Any]


class RedisBus:
    """The client must be created with decode_responses=True."""

    def __init__(self, redis: Redis, retry_after: timedelta = timedelta(seconds=30)) -> None:
        self._redis: Any = redis  # the library's own types do not describe stream replies
        self._retry_milliseconds = int(retry_after / timedelta(milliseconds=1))
        self._consumer = new_id().hex
        self._subscriptions: list[_Subscription] = []

    async def publish(self, event: Event) -> None:
        await self._redis.xadd(STREAM, {"name": event.name, "event": event.to_json()})

    def subscribe[E: Event](self, handler_name: str, event_type: type[E], handler: Handler[E]) -> None:
        group = f"{handler_name}:{event_type.name}"
        if any(s.group == group for s in self._subscriptions):
            raise ValueError(f"handler {handler_name} already receives {event_type.name}")
        self._subscriptions.append(_Subscription(group, event_type, handler))

    async def poll(self, limit: int = 100) -> int:
        """Handle waiting events once and return how many succeeded. Failures are raised at the end."""
        handled = 0
        failures: list[Exception] = []
        for subscription in self._subscriptions:
            await self._create_group(subscription.group)
            for message_id, fields in await self._waiting(subscription.group, limit):
                try:
                    handled += await self._handle(subscription, fields)
                except Exception as error:  # noqa: BLE001 - raised below; the message stays unconfirmed
                    failures.append(error)
                else:
                    await self._redis.xack(STREAM, subscription.group, message_id)
        if failures:
            raise ExceptionGroup("event handlers failed", failures)
        return handled

    async def _create_group(self, group: str) -> None:
        """Start at the first event, so nothing published earlier is missed."""
        try:
            await self._redis.xgroup_create(STREAM, group, id="0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    async def _waiting(self, group: str, limit: int) -> list[_Message]:
        """Unfinished events from a stopped or failed handler first, then new ones."""
        claimed = await self._redis.xautoclaim(
            STREAM, group, self._consumer, min_idle_time=self._retry_milliseconds, count=limit
        )
        new = await self._redis.xreadgroup(group, self._consumer, {STREAM: ">"}, count=limit)
        streams = new.values() if isinstance(new, dict) else [messages for _, messages in new or []]
        fresh = [message for messages in streams for message in messages]
        return [*claimed[1], *fresh]

    @staticmethod
    async def _handle(subscription: _Subscription, fields: dict[str, str]) -> int:
        if fields.get("name") != subscription.event_type.name:
            return 0
        await subscription.handler(event_from_json(fields["name"], fields["event"]))
        return 1
