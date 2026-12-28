"""Routes for trading days, events and restrictions."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission, Principal, TradingCalendar, requires
from quantdesk.market_events.errors import EventError
from quantdesk.market_events.models import EventKind, MarketEvent, NewEvent
from quantdesk.market_events.service import MarketEventService

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
_LONGEST = timedelta(days=366)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EventBody(_Body):
    kind: EventKind
    instrument_id: UUID | None = None
    starts_at: AwareDatetime
    ends_at: AwareDatetime | None = None
    available_at: AwareDatetime
    source: Words
    title: Words


class RevisionBody(_Body):
    available_at: AwareDatetime
    source: Words
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    cancelled: bool = False


class EventView(BaseModel):
    key: UUID
    version: int
    kind: EventKind
    instrument_id: UUID | None
    starts_at: datetime
    ends_at: datetime | None
    available_at: datetime
    source: str
    title: str
    cancelled: bool


class EarningsView(BaseModel):
    status: str
    at: datetime | None


class EventsView(BaseModel):
    as_of: datetime
    events: list[EventView]
    active_restrictions: list[EventView]
    earnings: EarningsView | None


class DayView(BaseModel):
    day: date
    opens: datetime
    closes: datetime


def _view(event: MarketEvent) -> EventView:
    return EventView(**{name: getattr(event, name) for name in EventView.model_fields})


def _user(request: Request) -> UUID:
    return cast(Principal, request.state.principal).user_id


def events_router(service: MarketEventService, calendar: TradingCalendar, clock: Clock) -> APIRouter:
    router = APIRouter(prefix="/api/v1/events", tags=["events"])

    @router.get("")
    @requires(Permission.VIEW)
    async def read(
        start: AwareDatetime,
        end: AwareDatetime,
        instrument_id: UUID | None = None,
        as_of: AwareDatetime | None = None,
    ) -> EventsView:
        now = clock.now()
        as_of = as_of or now
        if as_of > now:
            raise EventError("The future is not known yet.")
        events = await service.between(instrument_id, start, end, as_of=as_of)
        active, earnings = [], None
        if instrument_id is not None:
            active = await service.restrictions(instrument_id, as_of=as_of)
            answer = await service.next_earnings(instrument_id, as_of=as_of)
            earnings = EarningsView(status=answer.status, at=answer.at)
        return EventsView(
            as_of=as_of,
            events=[_view(event) for event in events],
            active_restrictions=[_view(event) for event in active],
            earnings=earnings,
        )

    @router.post("")
    @requires(Permission.RESEARCH)
    async def add(body: EventBody, request: Request) -> EventView:
        return _view(await service.record(NewEvent(**body.model_dump()), by=_user(request)))

    @router.post("/{event_id}/revisions")
    @requires(Permission.RESEARCH)
    async def revise(event_id: UUID, body: RevisionBody, request: Request) -> EventView:
        return _view(await service.revise(event_id, by=_user(request), **body.model_dump()))

    @router.get("/calendar")
    @requires(Permission.VIEW)
    async def days(start: date, end: date) -> list[DayView]:
        """Both days are included."""
        if end - start > _LONGEST:
            raise EventError("Ask for at most one year.")
        first, last = (datetime.combine(day, time(), UTC) for day in (start, end + timedelta(days=1)))
        return [DayView(day=s.day, opens=s.opens, closes=s.closes) for s in calendar.sessions(first, last)]

    return router
