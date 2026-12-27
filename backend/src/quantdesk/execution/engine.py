"""The trading loop. Backtest, replay and paper run this same code.

Everything it knows comes from saved steps, orders and trades. So a restart changes nothing, and the same data
gives the same orders.
"""

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from quantdesk.core.clock import Clock
from quantdesk.core.domain import OrderIntent, OrderState, Purpose, TradingCalendar
from quantdesk.core.errors import AppError
from quantdesk.core.ids import new_trace_id
from quantdesk.execution.errors import CannotLeaveError, StrategyStoppedError
from quantdesk.execution.models import ZERO, Held, Turn
from quantdesk.execution.ports import (
    FillSeen,
    Levels,
    Market,
    Orders,
    Steps,
    Strategies,
    TradeReader,
    Values,
    Watching,
)
from quantdesk.execution.service import PURPOSES, OrderPlanner, Scene
from quantdesk.orders.models import SavedOrder, Seen
from quantdesk.slippage.calibration import Observation
from quantdesk.slippage.models import Market as SeenMarket
from quantdesk.strategies.models import Action, Deployment, Emergency, Holding, Moment, Ready, Stage, StepKind

_LOGGER = logging.getLogger(__name__)
S = OrderState

_LOOK_EVERY = timedelta(seconds=5)
"""How often the rules are checked (my choice)."""
_RESUME = timedelta(minutes=1)
"""A step without an order is finished after a restart, but only while it is this new (my choice)."""
_ENTRY_WAITS = timedelta(seconds=60)
_EXIT_WAITS = timedelta(seconds=15)
"""Then the order is cancelled. A new exit follows with a new price (my choices)."""
_TRY_AGAIN = timedelta(seconds=15)
_LONGEST_PAUSE = timedelta(minutes=5)
"""After exits that failed, the time between two tries doubles up to this (my choices)."""
_TELL_AFTER = 3
_FAILED = frozenset({S.REJECTED, S.NOT_RECEIVED})
_NO_EXIT = _FAILED | {S.RISK_REFUSED, S.EXPIRED, S.DECLINED}
_EXITS = frozenset({Purpose.EXIT, Purpose.UNIVERSAL_EXIT})


@dataclass(frozen=True, slots=True)
class EngineParts:
    strategies: Strategies
    steps: Steps
    orders: Orders
    trades: TradeReader
    values: Values
    market: Market
    levels: Levels
    planner: OrderPlanner
    calendar: TradingCalendar
    clock: Clock
    max_price_age: timedelta
    watching: Watching | None = None
    """None in a backtest, where every price is there."""
    fills_seen: FillSeen | None = None


class Engine:
    def __init__(self, parts: EngineParts) -> None:
        self._parts = parts
        self._clock = parts.clock
        self._awake: set[UUID] = set()
        """Strategies whose steps from before a restart are finished."""
        self._looked_at: dict[UUID, datetime] = {}
        self._told: set[tuple[UUID, int]] = set()
        self._learned: set[str] = set()

    # ---- one account ----

    async def cycle(self, account_id: UUID) -> list[Turn]:
        """Orders first, then the comparison with the broker, then every strategy."""
        orders, now = self._parts.orders, self._clock.now()
        await orders.tick(account_id)
        if await orders.is_check_due(account_id):
            await orders.reconcile(account_id)
        last = self._looked_at.get(account_id)
        if last is not None and now - last < _LOOK_EVERY:
            return []
        self._looked_at[account_id] = now
        turns = []
        for item in await self._parts.strategies.deployments(account_id, active=True):
            try:
                turns.append(await self.turn(item))
            except Exception:  # one strategy never stops the others
                self._awake.discard(item.id)
                _LOGGER.exception("execution.turn_failed", extra={"fields": {"deployment": str(item.id)}})
        return turns

    # ---- one strategy ----

    async def turn(self, item: Deployment) -> Turn:
        parts, now = self._parts, self._clock.now()
        ready = await parts.strategies.ready(item.version_id, item.values)
        orders = await parts.orders.of_strategy(item.account_id, item.version_id)
        item = await self._after_errors(item, ready, orders)
        await self._learn(orders)
        scene = await self._scene(item, ready, now)
        if parts.watching is not None:
            await parts.watching.watch(sorted(scene.facts.keys() | _needed(scene)))
        if not parts.calendar.is_open(now):
            return Turn(notes=("The market is closed.",))
        if any([await self._too_old(order, now) for order in orders if order.is_open]):
            orders = await parts.orders.of_strategy(item.account_id, item.version_id)
            scene = await self._scene(item, ready, now)
        steps = await parts.steps.all(item.run)
        done: list[SavedOrder] = []
        notes: list[str] = []
        if item.id not in self._awake:
            known = {order.intent.intent_id for order in orders}
            new = [
                step
                for step in steps
                if step.id not in known
                and now - step.at <= _RESUME
                and (item.stage is Stage.RUNNING or step.step.kind is not StepKind.ENTRY)
            ]
            await self._act(new, scene, done, notes)
            self._awake.add(item.id)
            if done:
                return Turn(tuple(done), tuple(notes))
        if item.stage is Stage.CLOSING and not scene.trades.held and not any(o.is_open for o in orders):
            await parts.strategies.set_stage(item.id, Stage.STOPPED, item.reason)
            return Turn(notes=("Everything is closed, so the strategy stopped.",))
        moment, reasons = await self._moment(scene, steps, orders)
        actions, found = await parts.strategies.step(item.run, moment, item.values)
        notes += [*reasons, *found]
        await self._act(actions, scene, done, notes)
        return Turn(tuple(done), tuple(notes))

    async def _scene(self, item: Deployment, ready: Ready, now: datetime) -> Scene:
        parts = self._parts
        trades = await parts.trades.of(item.run, item.created_at)
        value = await parts.values.value(item.account_id)
        working = [order for order in await parts.orders.open(item.account_id) if order.left]
        ids = set(ready.instrument_ids) | {held.holder.instrument_id for held in value.held}
        ids |= {leg.instrument_id for order in working for leg in order.left}
        ids |= {instrument for trade in trades.held for instrument in trade.quantities}
        facts = await parts.market.facts(ids, now)
        return Scene(now, item, ready, value, working, trades, facts)

    async def _after_errors(self, item: Deployment, ready: Ready, orders: Sequence[SavedOrder]) -> Deployment:
        """An order that the broker refused is a sign that something is wrong. Nothing new begins."""
        failed = [order for order in orders if order.state in _FAILED and order.updated_at > item.changed_at]
        if item.stage is not Stage.RUNNING or not failed:
            return item
        closes = ready.document.limits.on_order_error == "exit_and_pause"
        reason = f"An order failed: {failed[-1].reason}"
        changed = await self._parts.strategies.set_stage(
            item.id, Stage.CLOSING if closes else Stage.PAUSED, reason[:500]
        )
        text = f"{ready.document.name} is '{changed.stage}' now. {reason}"
        _LOGGER.error("execution.strategy_stopped", exc_info=StrategyStoppedError(text))
        return changed

    async def _too_old(self, order: SavedOrder, now: datetime) -> bool:
        """An order with an old price is taken back. True if it was cancelled."""
        waits = _EXIT_WAITS if order.intent.purpose in _EXITS else _ENTRY_WAITS
        if order.sent_at is None or now - order.sent_at < waits or order.cancel_asked:
            return False
        await self._parts.orders.cancel(order.id)
        return True

    # ---- what the strategy sees ----

    async def _moment(
        self, scene: Scene, steps: Sequence[Action], orders: Sequence[SavedOrder]
    ) -> tuple[Moment, list[str]]:
        item, now = scene.item, scene.as_of
        level = await self._parts.levels.level(item.account_id)
        blocked = list(await self._parts.orders.blocked(item.account_id))
        if blocked or item.stage is not Stage.RUNNING:
            level = max(level, Emergency.PAUSED)
        if item.stage is Stage.PAUSED:
            blocked.append(f"The strategy is paused. {item.reason}")
        by_id = {step.id: step for step in steps}
        unsettled = await self._parts.orders.unsettled(item.account_id)
        working = {order.id for order in orders if order.is_open} | unsettled
        entering = {
            (by_id[made].step.set_id, by_id[made].step.instrument_id)
            for made, order in ((order.intent.intent_id, order) for order in orders)
            if made in by_id and order.id in working and order.intent.purpose == Purpose.ENTRY
        }
        moment = Moment(
            as_of=now,
            holdings=tuple(
                self._holding(held, by_id[held.entry_id], scene, orders, working)
                for held in scene.trades.held
                if held.entry_id in by_id
            ),
            entering=frozenset(entering),
            result=_result_of_all(scene),
            emergency=level,
            without_price=frozenset(i for i in scene.ready.instrument_ids if not self._is_fresh(i, scene)),
            leave=item.reason or "the strategy is closed" if item.stage is Stage.CLOSING else "",
        )
        return moment, blocked

    def _is_fresh(self, instrument_id: UUID, scene: Scene) -> bool:
        found = scene.facts.get(instrument_id)
        if found is None or found.bid is None or found.ask is None:
            return False
        return scene.as_of - found.known_at <= self._parts.max_price_age

    def _holding(
        self,
        held: Held,
        entry: Action,
        scene: Scene,
        orders: Sequence[SavedOrder],
        working: Collection[str],
    ) -> Holding:
        mine = [order for order in orders if order.entry_id == held.entry_id]
        ends = [scene.facts[i].instrument.expiry for i in held.quantities if i in scene.facts]
        busy = (
            any(order.id in working for order in mine)
            or self._waits(held, mine, scene.as_of)
            or not all(self._is_fresh(i, scene) for i in held.quantities)
        )
        return Holding(
            entry_id=held.entry_id,
            set_id=entry.step.set_id,
            instrument_id=entry.step.instrument_id,
            opened_at=held.opened_at,
            result=_result(held, scene),
            expiry=min((day for day in ends if day is not None), default=None),
            busy=busy,
        )

    def _waits(self, held: Held, orders: Sequence[SavedOrder], now: datetime) -> bool:
        """After exits that failed one after the other, the next one waits longer and a person is told."""
        failed = 0
        exits = [order for order in orders if order.intent.purpose in _EXITS]
        for order in reversed(exits):
            if order.state not in _NO_EXIT or any(order.done):
                break
            failed += 1
        if not failed:
            return False
        if failed >= _TELL_AFTER and (held.entry_id, failed) not in self._told:
            self._told.add((held.entry_id, failed))
            text = f"A position could not be closed {failed} times. {exits[-1].reason}"
            _LOGGER.error("execution.cannot_leave", exc_info=CannotLeaveError(text))
        pause = min(_TRY_AGAIN * 2 ** min(failed - 1, 10), _LONGEST_PAUSE)
        return now - exits[-1].updated_at < pause

    # ---- what the strategy does ----

    async def _act(
        self, actions: Sequence[Action], scene: Scene, done: list[SavedOrder], notes: list[str]
    ) -> None:
        """One after the other. Each new order sees the money that the one before it needs."""
        for action in actions:
            if done:
                scene = await self._scene(scene.item, scene.ready, scene.as_of)
            try:
                order = await self._place(action, scene)
            except AppError as error:
                notes.append(f"{action.step.set_id}: {error.message}")
                continue
            done.append(order)
            if order.state is S.RISK_REFUSED:
                notes.append(f"{action.step.set_id}: {order.reason}")

    async def _place(self, action: Action, scene: Scene) -> SavedOrder:
        item, step = scene.item, action.step
        missing = {contract.instrument_id for contract in action.contracts} - scene.facts.keys()
        if missing:
            more = await self._parts.market.facts(missing | scene.facts.keys(), scene.as_of)
            scene = Scene(scene.as_of, item, scene.ready, scene.value, scene.working, scene.trades, more)
        wanted = await self._parts.planner.plan(action, scene)
        intent = OrderIntent(
            intent_id=action.id,
            account_id=item.account_id,
            strategy_version_id=item.version_id,
            mode=item.mode,
            legs=wanted.legs,
            limit_price=wanted.limit_price,
            purpose=PURPOSES[step.kind],
            created_at=scene.as_of,
            trace_id=new_trace_id(self._clock),
        )
        entry_id = action.id if step.kind is StepKind.ENTRY else step.entry_id
        return await self._parts.orders.place(
            intent, entry_id=entry_id, planned_loss=wanted.planned_loss, seen=await self._seen(intent, scene)
        )

    # ---- learning from real prices ----

    async def _seen(self, intent: OrderIntent, scene: Scene) -> Seen | None:
        if len(intent.legs) != 1 or self._parts.fills_seen is None:
            return None
        instrument_id = intent.legs[0].instrument_id
        found = scene.facts[instrument_id]
        if found.bid is None or found.ask is None:
            return None
        volatility = await self._parts.market.daily_volatility(instrument_id, scene.as_of)
        return Seen(found.bid, found.ask, found.daily_volume, volatility)

    async def _learn(self, orders: Sequence[SavedOrder]) -> None:
        """Compare the prices of finished orders with the market that was seen. The same fill counts once."""
        learn = self._parts.fills_seen
        for order in orders:
            seen = order.seen
            if learn is None or seen is None or order.is_open or order.id in self._learned:
                continue
            self._learned.add(order.id)
            if not seen.daily_volume or seen.daily_volatility is None:
                continue
            market = SeenMarket(seen.bid, seen.ask, seen.daily_volume, seen.daily_volatility)
            for fill in await self._parts.orders.fills(order.id):
                name = f"{order.intent.account_id}/{fill.broker_fill_id}"
                real = Observation(fill.side, fill.quantity, fill.price, market)
                await learn.record_fill(name, fill.instrument_id, real, order.intent.mode, fill.filled_at)


def _needed(scene: Scene) -> set[UUID]:
    return set(scene.ready.instrument_ids) | {i for held in scene.trades.held for i in held.quantities}


def _worth(held: Held, scene: Scene) -> Decimal | None:
    """The money it brought so far, plus what the rest is worth now. None if a price is missing."""
    total = held.money
    for instrument_id, quantity in held.quantities.items():
        found = scene.facts.get(instrument_id)
        if found is None or found.bid is None or found.ask is None or found.bid > found.ask:
            return None
        total += quantity * found.middle * found.instrument.multiplier
    return total


def _result(held: Held, scene: Scene) -> Decimal | None:
    worth = _worth(held, scene)
    return None if worth is None or not held.paid else worth / held.paid


def _result_of_all(scene: Scene) -> Decimal | None:
    total = sum(scene.trades.results, ZERO)
    for held in scene.trades.held:
        worth = _worth(held, scene)
        if worth is None:
            return None
        total += worth
    return total / scene.item.capital
