"""From a step of a strategy to an order: which legs, how many, and at which price."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import UUID

from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import Leg, OrderIntent, Purpose, Side, Signal
from quantdesk.execution.errors import NoOrderError
from quantdesk.execution.models import ZERO, Held, Trades, Wanted
from quantdesk.execution.ports import Market
from quantdesk.orders.models import SavedOrder
from quantdesk.portfolio.models import AccountValue
from quantdesk.risk.models import Book, Facts, signed, units_of
from quantdesk.sizing.models import FEWEST_TRADES, PastTrades, SizingSnapshot
from quantdesk.sizing.ports import PositionSizer
from quantdesk.strategies.compiler import stop_distance
from quantdesk.strategies.models import Action, Deployment, Ready, ReadySet, StepKind
from quantdesk.strategies.schema import Add, OptionLeg, Reduce, SharesLeg

_TRADING_DAYS = Decimal(252)
_MOST_LEGS = 4
"""More do not fit in one order at every broker."""
PURPOSES = {
    StepKind.ENTRY: Purpose.ENTRY,
    StepKind.ADJUSTMENT: Purpose.ADJUSTMENT,
    StepKind.EXIT: Purpose.EXIT,
    StepKind.UNIVERSAL_EXIT: Purpose.UNIVERSAL_EXIT,
}


@dataclass(frozen=True, slots=True)
class Scene:
    """Everything that is known in one turn."""

    as_of: datetime
    item: Deployment
    ready: Ready
    value: AccountValue
    working: Sequence[SavedOrder]
    """Every open order of the account."""
    trades: Trades
    facts: Mapping[UUID, Facts]


def limit_price(legs: Sequence[Leg], facts: Mapping[UUID, Facts]) -> Decimal:
    """The worst price that is shown now, for one unit, with room for the effect of the size.

    Several legs have one net price. A way out gets twice the room, because it may be larger than an entry.
    """
    total, ticks = ZERO, []
    for leg in legs:
        found = facts.get(leg.instrument_id)
        if found is None:
            raise NoOrderError("There is no price now.")
        shown = found.ask if leg.side is Side.BUY else found.bid
        if shown is None:
            raise NoOrderError("There is no price now.")
        ticks.append(found.instrument.tick_size)
        room = found.room if leg.opens_position else 2 * found.room
        shown *= 1 + (room if leg.side is Side.BUY else -room)
        total += signed(leg) * shown if len(legs) > 1 else shown
    if len(legs) > 1:
        total /= units_of(legs)
    up = len(legs) > 1 or legs[0].side is Side.BUY  # a higher net price is always the worse one
    tick = min(ticks)
    return (total / tick).to_integral_value(ROUND_CEILING if up else ROUND_FLOOR) * tick


class OrderPlanner:
    """Sizing is asked here. Risk decides again, on its own, when the order is placed."""

    def __init__(self, sizer: PositionSizer, market: Market, order: OrderLimits, risk: RiskLimits) -> None:
        self._sizer = sizer
        self._market = market
        self._order = order
        self._risk = risk

    async def plan(self, action: Action, scene: Scene) -> Wanted:
        step = action.step
        rules = next(item for item in scene.ready.sets if item.rule.id == step.set_id)
        if step.kind is StepKind.ENTRY:
            return await self._enter(action, rules, scene)
        held = next((item for item in scene.trades.held if item.entry_id == step.entry_id), None)
        if held is None:
            raise NoOrderError("This position does not exist any more.")
        if step.kind is StepKind.ADJUSTMENT:
            return self._adjust(action, rules, held, scene)
        return _priced(_leaving(held, scene.facts), scene.facts)

    # ---- entries ----

    async def _enter(self, action: Action, rules: ReadySet, scene: Scene) -> Wanted:
        one = _one_unit(action, rules)
        limit = limit_price(one, scene.facts)
        first = scene.facts[one[0].instrument_id].instrument
        most = _most_lost(one, limit, scene.facts)
        stop = stop_distance(rules.rule, abs(limit))
        fees = await self._market.fees_per_unit(_intent(action, scene, one, limit), scene.as_of)
        volumes = [_per_unit(scene.facts[leg.instrument_id].daily_volume, leg) for leg in one]
        value, root = scene.value, _root(scene.facts[one[0].instrument_id])
        snapshot = SizingSnapshot(
            as_of=scene.as_of,
            equity=None if value.equity is None else min(value.equity, scene.item.capital),
            cash=_free_cash(scene),
            price=most,
            multiplier=first.multiplier,
            cost_per_unit=fees,
            daily_volume=None if None in volumes else min(v for v in volumes if v is not None),
            held_value=_already(root, scene),
            max_order_value=self._order.max_order_value,
            max_position=self._risk.portfolio.max_position,
            max_share_of_volume=self._order.max_share_of_daily_volume,
            volatility=await self._volatility(action, rules, scene),
            stop_distance=stop,
            past_trades=past_trades(scene.trades.results),
        )
        now, step = scene.as_of, action.step
        signal = Signal(
            scene.item.version_id,
            step.instrument_id,
            Decimal(1),
            now,
            now + timedelta(minutes=1),
            (step.reason,),
        )
        sized = self._sizer.size(rules.sizing, signal, snapshot)
        if not sized.quantity:
            raise NoOrderError(f"The size is zero: {sized.reason or 'the method asks for less than one'}.")
        # Risk works out by itself what options can lose.
        planned = None if stop is None or first.right is not None else stop * first.multiplier
        return Wanted(_times(one, sized.quantity), limit, planned)

    async def _volatility(self, action: Action, rules: ReadySet, scene: Scene) -> Decimal | None:
        """Of the share or future. An option moves differently, so it has none."""
        if any(isinstance(leg, OptionLeg) for leg in rules.rule.legs):
            return None
        daily = await self._market.daily_volatility(action.step.instrument_id, scene.as_of)
        return None if daily is None else daily * _TRADING_DAYS.sqrt()

    # ---- open positions ----

    def _adjust(self, action: Action, rules: ReadySet, held: Held, scene: Scene) -> Wanted:
        rule = next(item.rule for item in rules.adjustments if item.rule.id == action.step.adjustment_id)
        legs = _position(held)
        units = units_of(legs)
        one = _times(legs, Decimal(1) / units)
        if isinstance(rule.action, Reduce):
            # Rounded up, because this step protects. One share cannot be halved, so it is closed.
            count = (units * rule.action.fraction).to_integral_value(ROUND_CEILING)
            return _priced(_against(_times(one, count)), scene.facts)
        if isinstance(rule.action, Add):
            count = (units * rule.action.fraction).to_integral_value(ROUND_FLOOR)
            if not count:
                raise NoOrderError("The part to add is smaller than one.")
            found = _priced(_times(one, count), scene.facts)
            stop = stop_distance(rules.rule, abs(found.limit_price))
            multiplier = scene.facts[one[0].instrument_id].instrument.multiplier
            return replace(found, planned_loss=None if stop is None else stop * multiplier)
        return _priced(_roll(action, legs, units), scene.facts)


def _priced(legs: tuple[Leg, ...], facts: Mapping[UUID, Facts]) -> Wanted:
    return Wanted(legs, limit_price(legs, facts))


def _one_unit(action: Action, rules: ReadySet) -> tuple[Leg, ...]:
    if action.contracts:
        return tuple(
            Leg(item.instrument_id, item.side, Decimal(item.ratio), opens_position=True)
            for item in action.contracts
        )
    (leg,) = rules.rule.legs
    if not isinstance(leg, SharesLeg):
        raise NoOrderError("No option was chosen.")
    return (Leg(action.step.instrument_id, leg.side, Decimal(1), opens_position=True),)


def _times(legs: Sequence[Leg], count: Decimal) -> tuple[Leg, ...]:
    return tuple(replace(leg, quantity=(leg.quantity * count).to_integral_value()) for leg in legs)


def _position(held: Held) -> tuple[Leg, ...]:
    """What is held, as if it were bought or sold again."""
    return tuple(
        Leg(item, Side.BUY if quantity > 0 else Side.SELL, abs(quantity), opens_position=True)
        for item, quantity in sorted(held.quantities.items(), key=lambda pair: str(pair[0]))
        if quantity
    )


def _against(legs: Sequence[Leg]) -> tuple[Leg, ...]:
    other = {Side.BUY: Side.SELL, Side.SELL: Side.BUY}
    return tuple(replace(leg, side=other[leg.side], opens_position=False) for leg in legs)


def _leaving(held: Held, facts: Mapping[UUID, Facts]) -> tuple[Leg, ...]:
    """After an assignment, shares and options can be there together. Each kind needs its own order.

    What was sold short goes first, because it has the larger risk. The next step closes the rest.
    """
    legs = _against(_position(held))
    kinds: dict[Decimal, list[Leg]] = {}
    for leg in legs:
        found = facts.get(leg.instrument_id)
        if found is None:
            raise NoOrderError("There is no price now.")
        kinds.setdefault(found.instrument.multiplier, []).append(leg)
    groups = sorted(kinds.values(), key=lambda group: all(leg.side is Side.SELL for leg in group))
    return tuple(groups[0])


def _roll(action: Action, legs: Sequence[Leg], units: int) -> tuple[Leg, ...]:
    """One order that closes the old options and opens the new ones."""
    if not action.contracts:
        raise NoOrderError("No option was chosen.")
    total: dict[UUID, Leg] = {leg.instrument_id: leg for leg in _against(legs)}
    for item in action.contracts:
        new = Leg(item.instrument_id, item.side, Decimal(item.ratio * units), opens_position=True)
        old = total.pop(new.instrument_id, None)
        change = signed(new) + (signed(old) if old else ZERO)
        if change:
            side = Side.BUY if change > 0 else Side.SELL
            total[new.instrument_id] = replace(new, side=side, quantity=abs(change))
    if not total:
        raise NoOrderError("The rules choose the same options again.")
    if len(total) > _MOST_LEGS:
        raise NoOrderError(f"This roll needs more than {_MOST_LEGS} legs in one order.")
    return tuple(total.values())


def _intent(action: Action, scene: Scene, legs: tuple[Leg, ...], limit: Decimal) -> OrderIntent:
    item = scene.item
    return OrderIntent(
        action.id, item.account_id, item.version_id, item.mode, legs, limit, PURPOSES[action.step.kind],
        scene.as_of, "sizing",
    )  # fmt: skip


def _per_unit(volume: Decimal | None, leg: Leg) -> Decimal | None:
    return None if volume is None else volume / leg.quantity


def _most_lost(one: tuple[Leg, ...], limit: Decimal, facts: Mapping[UUID, Facts]) -> Decimal | None:
    """What one unit needs, as a price. For options it is what can be lost. None if that has no end."""
    if len(one) == 1 and facts[one[0].instrument_id].instrument.right is None:
        return limit
    book = Book(facts)
    cost = book.trade(one, limit).cost
    worst = book.worst({leg.instrument_id: signed(leg) for leg in one})
    if worst.uncovered:
        return None
    return (cost - worst.lowest) / facts[one[0].instrument_id].instrument.multiplier


def _root(facts: Facts) -> UUID:
    return facts.instrument.underlying_id or facts.instrument.id


def _already(root: UUID, scene: Scene) -> Decimal | None:
    """What is held or ordered of the same share, with the options on it."""
    total = ZERO
    parts = [(item.holder.instrument_id, item.quantity) for item in scene.value.held]
    parts += [(leg.instrument_id, leg.quantity) for order in scene.working for leg in order.left]
    for instrument_id, quantity in parts:
        found = scene.facts.get(instrument_id)
        if found is None or found.bid is None or found.ask is None:
            return None
        if _root(found) == root:
            total += abs(quantity) * found.middle * found.instrument.multiplier
    return total


def _free_cash(scene: Scene) -> Decimal | None:
    """Money for orders that still work is not free."""
    cash, book = scene.value.cash, Book(scene.facts)
    for order in scene.working:
        left = order.left
        if not left:
            continue
        if any(leg.instrument_id not in scene.facts for leg in left):
            return None
        cash -= max(book.trade(left, order.intent.limit_price).cost, ZERO)
    return max(cash, ZERO)


def past_trades(results: Sequence[Decimal]) -> PastTrades | None:
    wins, losses = [r for r in results if r > 0], [-r for r in results if r <= 0]
    if len(results) < FEWEST_TRADES or not wins or not any(losses):
        return None
    payoff = (sum(wins, ZERO) / len(wins)) / (sum(losses, ZERO) / len(losses))
    return PastTrades(len(results), Decimal(len(wins)) / len(results), payoff)
