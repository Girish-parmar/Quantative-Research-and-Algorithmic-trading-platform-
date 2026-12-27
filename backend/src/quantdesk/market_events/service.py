"""Record events, and answer what was known about them at a given time."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy.exc import IntegrityError

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.instruments.errors import InstrumentNotFoundError
from quantdesk.instruments.models import Kind, Source
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.market_events.errors import EventError, EventNotFoundError
from quantdesk.market_events.models import (
    RESTRICTIONS,
    EarningsDate,
    EventKind,
    HaltNotice,
    MarketEvent,
    NewEvent,
)
from quantdesk.market_events.repository import EventRepository

_LOOK_AHEAD = timedelta(days=400)
"""Companies report every quarter, so a next date further away than this is not useful."""


class MarketEventService:
    def __init__(self, database: Database, clock: Clock, instruments: InstrumentReader) -> None:
        self._database = database
        self._clock = clock
        self._instruments = instruments

    async def record(self, event: NewEvent, *, by: UUID) -> MarketEvent:
        return await self._add(event, uuid4(), version=1, by=by)

    async def revise(
        self,
        key: UUID,
        *,
        by: UUID | None,
        source: str,
        available_at: datetime,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        cancelled: bool = False,
    ) -> MarketEvent:
        """Add a new version. Times that are not given stay the same."""
        old = await self._latest(key)
        if old is None:
            raise EventNotFoundError("This event does not exist.")
        if available_at <= old.available_at:
            raise EventError("A change must be announced after the version it replaces.")
        new = NewEvent(
            old.kind,
            old.instrument_id,
            starts_at or old.starts_at,
            ends_at or old.ends_at,
            available_at,
            source,
            old.title,
        )
        return await self._add(new, key, version=old.version + 1, by=by, cancelled=cancelled)

    async def sync_halts(self, notices: Sequence[HaltNotice]) -> int:
        """Record new halts and new resume times of our own instruments. Returns how many changed."""
        changed = 0
        for notice in notices:
            now = self._clock.now()
            try:
                item = await self._instruments.from_symbol(Source.OWN, notice.symbol, now)
            except InstrumentNotFoundError:
                continue  # the list covers the whole market
            changed += await self._sync_halt(item.id, notice, now)
        return changed

    async def _sync_halt(self, instrument_id: UUID, notice: HaltNotice, now: datetime) -> bool:
        key = uuid5(NAMESPACE_URL, f"halt/{instrument_id}/{notice.halted_at.isoformat()}")
        old = await self._latest(key)
        if old is not None and old.ends_at == notice.resumes_at:
            return False
        ends = notice.resumes_at
        source, title = "exchange halt list", f"Trading halt {notice.reason}".strip()
        event = NewEvent(EventKind.HALT, instrument_id, notice.halted_at, ends, now, source, title)
        if old is not None and now <= old.available_at:
            raise EventError("A change must be announced after the version it replaces.")
        await self._add(event, key, version=old.version + 1 if old else 1, by=None)
        return True

    async def between(
        self, instrument_id: UUID | None, start: datetime, end: datetime, *, as_of: datetime
    ) -> list[MarketEvent]:
        """Events that touch the period, as known at `as_of`. Market-wide events are included."""
        ids = await self._with_underlying(instrument_id, as_of) if instrument_id else []
        async with self._database.transaction() as session:
            return await EventRepository(session).known(ids, start, end, as_of)

    async def splits_of_many(
        self, instrument_ids: Sequence[UUID], start: datetime, end: datetime, *, as_of: datetime
    ) -> dict[UUID, list[datetime]]:
        """When each of these had a split, as known at `as_of`, with one question to the database."""
        async with self._database.transaction() as session:
            events = await EventRepository(session).known(instrument_ids, start, end, as_of)
        found: dict[UUID, list[datetime]] = {}
        for event in events:
            if event.kind is EventKind.SPLIT and event.instrument_id is not None:
                found.setdefault(event.instrument_id, []).append(event.starts_at)
        return found

    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]:
        """What limits trading at this moment. An option also has those of its share."""
        found = await self.between(instrument_id, as_of, as_of, as_of=as_of)
        return [e for e in found if e.kind in RESTRICTIONS]

    async def next_earnings(self, instrument_id: UUID, *, as_of: datetime) -> EarningsDate:
        item = await self._instruments.get(instrument_id, as_of)
        if item.underlying_id is not None:
            item = await self._instruments.get(item.underlying_id, as_of)
        if item.kind is not Kind.SHARE:
            return EarningsDate("none")
        for event in await self.between(item.id, as_of, as_of + _LOOK_AHEAD, as_of=as_of):
            if event.kind is EventKind.EARNINGS and event.starts_at >= as_of:
                return EarningsDate("known", event.starts_at)
        return EarningsDate("unknown")

    async def earnings_over_time(
        self, instrument_id: UUID, moments: Sequence[datetime]
    ) -> list[EarningsDate]:
        """The same answers as `next_earnings` at each moment, with one question to the database."""
        if not moments:
            return []
        item = await self._instruments.get(instrument_id, moments[-1])
        if item.kind is not Kind.SHARE:
            return [EarningsDate("none")] * len(moments)
        async with self._database.transaction() as session:
            versions = await EventRepository(session).versions(item.id, EventKind.EARNINGS, max(moments))
        return [_next_known(versions, moment) for moment in moments]

    async def _with_underlying(self, instrument_id: UUID, as_of: datetime) -> list[UUID]:
        item = await self._instruments.get(instrument_id, as_of)
        return [item.id, *([item.underlying_id] if item.underlying_id else [])]

    async def _latest(self, key: UUID) -> MarketEvent | None:
        async with self._database.transaction() as session:
            return await EventRepository(session).latest(key)

    async def _add(
        self, event: NewEvent, key: UUID, *, version: int, by: UUID | None, cancelled: bool = False
    ) -> MarketEvent:
        now = self._clock.now()
        if event.available_at > now:
            raise EventError("An event cannot be announced in the future.")
        try:
            async with self._database.transaction() as session:
                return await EventRepository(session).add(
                    event, key=key, version=version, cancelled=cancelled, at=now, by=by
                )
        except IntegrityError as error:
            raise EventError("The instrument is unknown, or the event was just changed.") from error


def _next_known(versions: Sequence[MarketEvent], moment: datetime) -> EarningsDate:
    """`versions` go from old to new, so the last one that was known then counts."""
    known = {event.key: event for event in versions if event.available_at <= moment}
    ahead = [
        event.starts_at
        for event in known.values()
        if not event.cancelled and moment <= event.starts_at <= moment + _LOOK_AHEAD
    ]
    return EarningsDate("known", min(ahead)) if ahead else EarningsDate("unknown")
