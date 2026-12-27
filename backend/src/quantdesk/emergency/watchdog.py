"""Acts at the broker when the main application does not. It keeps going without the database.

Only this module may close positions without the risk check, and it can only make them smaller.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import UUID

from quantdesk.brokers.models import BrokerOrder, BrokerPosition
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Side
from quantdesk.core.errors import AppError, BrokerError, ErrorCode
from quantdesk.core.ids import emergency_order_id, is_emergency, new_id
from quantdesk.emergency.errors import CannotCloseError
from quantdesk.emergency.models import Event, Known, Level, Local, Pace, Standing, Try
from quantdesk.emergency.ports import Alarm, Central, Disk, Market, Memory, Reach
from quantdesk.emergency.runbook import reach

_LOGGER = logging.getLogger(__name__)
_SECOND = timedelta(seconds=1)
SILENT = 30 * _SECOND
"""From the design: a trading process that is silent for this long has stopped."""
_SLEPT = 10 * _SECOND
"""If a look comes this late, the whole computer slept. The others get their 30 seconds again."""
_CENTRAL_SECONDS = 3
_BROKER_SECONDS = 20
_LAST_ORDERS = 10 * _SECOND
"""An order that risk approved just before the level changed can still arrive. Closing begins after it."""
_NEW_PRICE = 10 * _SECOND
_LOOK_AGAIN = 15 * _SECOND
_TELL_AFTER = timedelta(minutes=3)
_TELL_AGAIN = timedelta(minutes=15)
_LOCK_ANYWAY = timedelta(minutes=1)
_TEST_EVERY = timedelta(minutes=1)
_FIRST_DISTANCE = Decimal("0.005")
_FIRST_OPTION_DISTANCE = Decimal("0.05")
_ZERO = Decimal(0)
"""The times and the first distances are my choice."""


@dataclass(frozen=True, slots=True)
class WatchdogParts:
    disk: Disk
    memory: Memory
    central: Central
    reach: Reach
    alarm: Alarm
    market: Market
    clock: Clock
    pace: Pace


def raised(local: Local, event: Event) -> Local:
    """A new level is only ever higher. The way back leads through the application."""
    if event.level is None or event.level <= local.standing.level:
        return local
    standing = Standing(event.account_id, event.level, event.text, event.source, event.at, event.id)
    return Local(standing, (*local.waiting, event))


class Watchdog:
    def __init__(self, parts: WatchdogParts) -> None:
        self._parts = parts
        self._clock = parts.clock
        self._known: dict[UUID, Known] = {item.account_id: item for item in parts.memory.load()}
        self._guards: dict[UUID, Guard] = {}
        now = parts.clock.now()
        self._looked_at = self._answered_at = self._watching_since = now
        self._first_seen: dict[UUID, datetime] = {}

    async def look(self) -> None:
        """Once a second. One account never waits for another."""
        now = self._clock.now()
        if now - self._looked_at > _SLEPT:
            self._watching_since = self._answered_at = now
        self._looked_at = now
        silent = await self._ask_central(now)
        accounts = list(self._known.values())
        results = await asyncio.gather(
            *(self._one(item, silent.get(item.account_id, "")) for item in accounts), return_exceptions=True
        )
        for item, problem in zip(accounts, results, strict=True):
            if isinstance(problem, Exception):
                fields = {"account": str(item.account_id)}
                _LOGGER.error("watchdog.failed", exc_info=problem, extra={"fields": fields})

    async def close(self) -> None:
        for guard in self._guards.values():
            await guard.close()

    # ---- the database side ----

    async def _ask_central(self, now: datetime) -> dict[UUID, str]:
        """Bring both sides together. Gives the accounts whose trading process is silent, and why."""
        try:
            async with asyncio.timeout(_CENTRAL_SECONDS):
                known, beats = await self._parts.central.known(), await self._parts.central.beats()
                self._remember(known)
                for account_id in self._parts.disk.accounts():
                    await self._send(account_id)
                self._follow(await self._parts.central.standings())
        except Exception as error:  # noqa: BLE001 - whatever is wrong, this process goes on without it
            _LOGGER.warning("watchdog.no_database", extra={"fields": {"problem": type(error).__name__}})
            if now - self._answered_at < SILENT:
                return {}
            return dict.fromkeys(self._known, "The database does not answer, so nobody watches the account.")
        self._answered_at = self._clock.now()
        text = "The trading process gave no sign for 30 seconds."
        return {item: text for item in self._known if now - self._last_sign(item, beats, now) > SILENT}

    def _last_sign(self, account_id: UUID, beats: Mapping[UUID, datetime], now: datetime) -> datetime:
        first = self._first_seen.setdefault(account_id, now)
        return max(beats.get(account_id, first), self._watching_since)

    def _remember(self, known: Sequence[Known]) -> None:
        new = {item.account_id: item for item in known}
        if new != self._known:
            self._parts.memory.keep(known)
            self._known = new

    async def _send(self, account_id: UUID) -> None:
        """What happened while the database was away."""
        sent = self._parts.disk.read(account_id).waiting
        for event in sent:
            await self._parts.central.save(event)
        if sent:
            self._parts.disk.change(
                account_id, lambda now: replace(now, waiting=tuple(e for e in now.waiting if e not in sent))
            )

    def _follow(self, standings: Mapping[UUID, Standing]) -> None:
        """The database decides, except for a level that it does not know yet."""
        for account_id in self._known:
            theirs = standings.get(account_id, Standing(account_id, Level.NORMAL))

            def follow(now: Local, theirs: Standing = theirs) -> Local:
                if any(event.level is not None for event in now.waiting):
                    return now
                if (now.standing.event_id, now.standing.level) == (theirs.event_id, theirs.level):
                    return now
                return Local(theirs, now.waiting)

            self._parts.disk.change(account_id, follow)

    # ---- one account ----

    async def _one(self, known: Known, silent: str) -> None:
        account_id = known.account_id
        local = self._parts.disk.read(account_id)
        if silent and local.standing.level < Level.CANCEL:
            event = Event(new_id(), account_id, self._clock.now(), "watchdog", silent, Level.CANCEL)
            local = self._parts.disk.change(account_id, lambda now: raised(now, event))
            await self._parts.alarm.tell(
                "PROCESS_STOPPED",
                "The watchdog stopped new trades",
                f"{silent} Entry orders are cancelled, orders that protect stay. {reach(known.contact)}",
            )
        guard = self._guards.get(account_id)
        if guard is None or guard.known != known:
            if guard is not None:
                await guard.close()
            guard = self._guards[account_id] = Guard(self._parts, known)
        await guard.act(local)
        if local.standing.level is Level.LOCKOUT and not _is_new_login(known, local.standing):
            local = self._parts.disk.read(account_id)
            waited = local.began_at is None or self._clock.now() - local.began_at >= _LOCK_ANYWAY
            if local.done or waited:
                await self._lock_out(account_id)

    async def _lock_out(self, account_id: UUID) -> None:
        """The login is thrown away here at once, and in the database as soon as it answers."""
        guard = self._guards.pop(account_id, None)
        if guard is not None:
            await guard.close()
        self._parts.memory.forget(account_id)
        self._known.pop(account_id, None)
        async with asyncio.timeout(_CENTRAL_SECONDS):
            await self._parts.central.lock(account_id)


class Guard:
    """Works on one account, step by step. After a restart it goes on from what is on the disk."""

    def __init__(self, parts: WatchdogParts, known: Known) -> None:
        self.known = known
        self._parts = parts
        self._clock = parts.clock
        self._id = known.account_id
        self._broker: BrokerPort | None = None
        self._next_look: datetime | None = None
        self._level = Level.NORMAL
        self._failures = 0

    async def close(self) -> None:
        if self._broker is not None:
            await self._broker.close()
            self._broker = None

    async def act(self, local: Local) -> None:
        now, level = self._clock.now(), local.standing.level
        if level is not self._level:
            self._level, self._next_look = level, None
        if self._next_look is not None and now < self._next_look:
            return
        try:
            async with asyncio.timeout(_BROKER_SECONDS):
                pause = await self._work(local, now)
        except Exception as error:  # noqa: BLE001 - it tries again, and a person is told
            self._next_look = now + 5 * _SECOND
            await self._no_answer(local, error)
            return
        self._failures = 0
        self._next_look = now + pause

    async def _work(self, local: Local, now: datetime) -> timedelta:
        """Gives the time until the next look."""
        if self._broker is None:
            self._broker = await self._parts.reach(self.known)
        level = local.standing.level
        if level < Level.CANCEL:
            await self._broker.account(self._id)  # an emergency is a bad moment to find a wrong login
            return _TEST_EVERY
        if local.began_at is None:
            local = self._change(lambda old: replace(old, began_at=now))
        if level is Level.FLATTEN:
            return await self._flatten(self._broker, local, now)
        left = await self._cancel(self._broker)
        pause = _SECOND if now - (local.began_at or now) < SILENT else _LOOK_AGAIN
        if left:
            return pause
        if not local.done:
            self._say("No order that could open a position is left at the broker.", done=True)
        return pause

    async def _no_answer(self, local: Local, error: Exception) -> None:
        self._failures += 1
        if self._failures == 3 or (local.standing.level >= Level.CANCEL and self._failures % 60 == 1):
            _LOGGER.error("watchdog.no_broker", exc_info=error)
            problem = error.message if isinstance(error, AppError) else type(error).__name__
            await self._parts.alarm.tell(
                ErrorCode.BROKER_DOWN,
                "The watchdog cannot reach the broker",
                f"In an emergency it could do nothing. {problem} {reach(self.known.contact)}",
            )

    # ---- level 2 ----

    async def _cancel(self, broker: BrokerPort) -> bool:
        """True while an order is left that could open or enlarge a position."""
        orders = await broker.open_orders(self._id)
        held = {p.instrument_id: p.quantity for p in await broker.positions(self._id)}
        wrong = _not_protecting(orders, held)
        for order in wrong:
            await self._try(lambda order=order: broker.cancel(order.client_order_id))  # type: ignore[misc]
        return bool(wrong)

    async def _try(self, call: Callable[[], Awaitable[None]]) -> None:
        """One order that cannot be cancelled does not save the others."""
        try:
            await call()
        except AppError:
            _LOGGER.warning("watchdog.cancel_failed", exc_info=True)

    # ---- level 3 ----

    async def _flatten(self, broker: BrokerPort, local: Local, now: datetime) -> timedelta:
        orders = await broker.open_orders(self._id)
        others = [order for order in orders if not is_emergency(order.client_order_id)]
        if others:
            await self._try(lambda: broker.cancel_all(self._id))
            return _SECOND
        began = local.began_at or now
        if now - began < _LAST_ORDERS:
            return _SECOND
        held = [item for item in await broker.positions(self._id) if item.quantity]
        if not held and not orders:
            if not local.done:
                self._say("Every position is closed.", done=True)
            return _LOOK_AGAIN
        if local.done:  # a late trade brought something back
            local = self._change(lambda old: replace(old, done=False))
        if not self._parts.market.is_open(now):
            self._say("The market is closed. The positions are closed when it opens.")
            soon = now - (_TELL_AGAIN - _TELL_AFTER)
            self._change(lambda old: replace(old, told_at=soon))
            return 5 * _SECOND
        await self._tell_if_stuck(local, held, began, now)
        for item in await self._ready(held):
            await self._step(broker, item, orders, now)
        return _SECOND

    async def _ready(self, held: Sequence[BrokerPosition]) -> list[BrokerPosition]:
        """What was sold short goes first. As long as a sold option is open, what covers it stays."""
        roots = {item.symbol: await self._root(item) for item in held}
        covered = {roots[item.symbol][0] for item in held if item.quantity < 0 and roots[item.symbol][1]}
        return [item for item in held if item.quantity < 0 or roots[item.symbol][0] not in covered]

    async def _root(self, item: BrokerPosition) -> tuple[UUID | None, bool]:
        """What lies under it, and whether it is an option."""
        if item.instrument_id is None:
            return None, False
        found = await self.known.book.get(item.instrument_id)
        return found.underlying_id or found.id, found.right is not None

    async def _step(
        self, broker: BrokerPort, item: BrokerPosition, orders: Sequence[BrokerOrder], now: datetime
    ) -> None:
        if item.instrument_id is None or item.price is None or item.price <= 0:
            self._say(f"{item.symbol} cannot be closed by software: it has no known price. Call the broker.")
            return
        last = self._parts.disk.read(self._id).tries.get(item.instrument_id)
        number = 1
        if last is not None:
            working = next((order for order in orders if order.client_order_id == last.order_id), None)
            waited = now - last.sent_at >= _NEW_PRICE
            if working is not None:
                left = sum((leg.quantity for leg in working.legs), _ZERO) - sum(working.filled, _ZERO)
                if waited or left > abs(item.quantity):  # a person may have sold by hand meanwhile
                    await self._try(lambda: broker.cancel(last.order_id))
                return
            if not waited and await broker.find(last.order_id) is None:
                return  # it may still arrive
            number = last.number + 1
        elif any(leg.instrument_id == item.instrument_id for order in orders for leg in order.legs):
            return
        limit = await self._limit(item, item.instrument_id, item.price, number)
        order_id, instrument_id = emergency_order_id(new_id()), item.instrument_id
        attempt = Try(number, order_id, now)
        self._change(lambda old: replace(old, tries={**old.tries, instrument_id: attempt}))
        try:
            await broker.reduce_position(self._id, instrument_id, abs(item.quantity), limit, order_id)
        except BrokerError as error:
            _LOGGER.warning("watchdog.close_failed", exc_info=True)
            self._say(f"{item.symbol}: {error.message}")
            return
        side = "Sell" if item.quantity > 0 else "Buy back"
        self._say(f"{side} {abs(item.quantity.normalize()):f} {item.symbol} at {limit} or better.")

    async def _limit(self, item: BrokerPosition, instrument_id: UUID, price: Decimal, number: int) -> Decimal:
        found, pace = await self.known.book.get(instrument_id), self._parts.pace
        is_option = found.right is not None
        first = _FIRST_OPTION_DISTANCE if is_option else _FIRST_DISTANCE
        most = pace.most_option_distance if is_option else pace.most_distance
        away = price * min(first * number, most)
        side = Side.SELL if item.quantity > 0 else Side.BUY
        worst = price - away if side is Side.SELL else price + away
        way = ROUND_FLOOR if side is Side.SELL else ROUND_CEILING
        return max((worst / found.tick_size).to_integral_value(way) * found.tick_size, found.tick_size)

    async def _tell_if_stuck(
        self, local: Local, held: Sequence[BrokerPosition], began: datetime, now: datetime
    ) -> None:
        since = local.told_at
        if now - began < _TELL_AFTER or (since is not None and now - since < _TELL_AGAIN):
            return
        self._change(lambda old: replace(old, told_at=now))
        names = ", ".join(sorted(item.symbol for item in held))
        text = f"These positions are still open: {names}. {reach(self.known.contact)}"
        _LOGGER.error("watchdog.still_open", exc_info=CannotCloseError(text))
        await self._parts.alarm.tell(
            ErrorCode.BROKER_REJECTED, "The emergency could not close everything", text
        )

    # ---- what is kept ----

    def _change(self, edit: Callable[[Local], Local]) -> Local:
        return self._parts.disk.change(self._id, edit)

    def _say(self, text: str, *, done: bool = False) -> None:
        """Each sentence is in the history once for each emergency."""
        event = Event(new_id(), self._id, self._clock.now(), "watchdog", text)

        def add(old: Local) -> Local:
            if text in old.said:
                return replace(old, done=old.done or done)
            return replace(old, waiting=(*old.waiting, event), said=(*old.said, text), done=old.done or done)

        self._change(add)


def _is_new_login(known: Known, standing: Standing) -> bool:
    """After a lockout a person connected the broker again. Until all is normal, only entries are stopped."""
    return standing.at is not None and known.connected_at is not None and known.connected_at > standing.at


def _not_protecting(orders: Sequence[BrokerOrder], held: Mapping[UUID | None, Decimal]) -> list[BrokerOrder]:
    """Orders that do more than make a position smaller. Together they must not cross zero either."""
    room, wrong = dict(held), []
    for order in sorted(orders, key=lambda order: order.updated_at):
        after = dict(room)
        for leg, done in zip(order.legs, order.filled, strict=True):
            left = leg.quantity - done
            change = left if leg.side is Side.BUY else -left
            old = after.get(leg.instrument_id, _ZERO)
            if left and (old * change >= 0 or abs(change) > abs(old)):
                wrong.append(order)
                break
            after[leg.instrument_id] = old + change
        else:
            room = after
    return wrong
