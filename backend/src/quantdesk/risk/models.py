"""What risk looks at: one order, one snapshot, and the arithmetic of what could be lost."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from math import gcd
from typing import NamedTuple
from uuid import UUID

from quantdesk.core.domain import Leg, OrderIntent, Side
from quantdesk.instruments.models import Instrument, Kind, Right
from quantdesk.market_events.models import EventKind
from quantdesk.risk.errors import UnknownValueError

ZERO = Decimal(0)
type Quantities = Mapping[UUID, Decimal]
"""Quantity for each instrument. Below zero is short."""


class Outcome(StrEnum):
    ALLOW = "allow"
    SHRINK = "shrink"
    REFUSE = "refuse"


@dataclass(frozen=True, slots=True)
class Facts:
    """What is known of one instrument now. What is not known is None."""

    instrument: Instrument
    bid: Decimal | None
    ask: Decimal | None
    known_at: datetime
    """When the price was last known to be right."""
    daily_volume: Decimal | None = None
    delta: Decimal | None = None
    gamma: Decimal | None = None
    margin: Decimal | None = None
    """What the broker asks for one futures contract."""
    room: Decimal = ZERO
    """How much worse than shown the price of an allowed order may become, as a share of it."""

    @property
    def middle(self) -> Decimal:
        bid, ask = known(self.bid, "bid", zero=True), known(self.ask, "ask")
        if bid > ask:
            raise UnknownValueError(f"The prices of {self.instrument.symbol} are crossed.")
        return (bid + ask) / 2


@dataclass(frozen=True, slots=True)
class WorkingOrder:
    """An order that may still fill. Its legs hold what is not filled yet."""

    intent_id: UUID
    strategy_version_id: UUID
    legs: tuple[Leg, ...]
    limit_price: Decimal | None
    sent: bool


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    account_id: UUID
    as_of: datetime
    equity: Decimal | None
    cash: Decimal | None
    """Free cash, without borrowing. Working orders are not taken off yet."""
    day_start_equity: Decimal | None
    peak_equity: Decimal | None
    positions: Quantities
    working: tuple[WorkingOrder, ...]
    facts: Mapping[UUID, Facts]
    """Of each instrument in the order, the positions and the working orders, and what lies under it."""
    orders_last_minute: int
    entries_today: int
    """Of this strategy."""
    fees_per_unit: Decimal | None
    blocked: tuple[str, ...]
    """Why no new entry is allowed: an emergency state, or records that disagree with the broker."""
    planned_loss: Decimal | None = None
    """What one unit loses if the strategy's stop is reached at its price. None means there is no stop."""
    restrictions: Mapping[UUID, frozenset[EventKind]] | None = None
    whole: Decimal = Decimal(1)
    """How many times larger the entry is of which this order is a part. Its limits count for the whole."""


@dataclass(frozen=True, slots=True)
class RuleResult:
    rule: str
    outcome: Outcome
    units: int
    """The largest size this rule allows."""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Decision:
    id: UUID
    intent: OrderIntent
    """As it was asked for."""
    outcome: Outcome
    units: int
    reduces_risk: bool
    results: tuple[RuleResult, ...]
    decided_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ApprovedOrder:
    """Only the risk service can make one that its own check accepts."""

    decision_id: UUID
    intent: OrderIntent
    """With the approved quantities."""
    units: int
    expires_at: datetime
    seal: bytes


@dataclass(frozen=True, slots=True)
class Use:
    """How much of one limit is used. A part of the account value, or a count."""

    rule: str
    used: Decimal | None
    """None if a price or a value is not known. It is never shown as zero."""
    limit: Decimal
    is_count: bool = False


def known(value: object, name: str, *, zero: bool = False) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or (not zero and value == 0):
        raise UnknownValueError(f"The {name} is missing or impossible.")
    return value


def signed(leg: Leg) -> Decimal:
    return leg.quantity if leg.side is Side.BUY else -leg.quantity


def units_of(legs: Iterable[Leg]) -> int:
    """One unit is the smallest whole form of the order: a 2 by 4 spread holds two units."""
    quantities = [leg.quantity for leg in legs]
    if any(quantity != quantity.to_integral_value() for quantity in quantities):
        raise UnknownValueError("Only whole shares and contracts can be ordered.")
    return gcd(*(int(quantity) for quantity in quantities))


def scaled(intent: OrderIntent, units: int) -> OrderIntent:
    full = units_of(intent.legs)
    legs = tuple(replace(leg, quantity=leg.quantity / full * units) for leg in intent.legs)
    return replace(intent, legs=legs)


class Worst(NamedTuple):
    """The worst outcome of what is held of one underlying, when its options expire."""

    uncovered: Decimal
    """How much is lost for each dollar of an endless rise. Zero means that the loss has an end."""
    lowest: Decimal
    """The smallest value, looking only at prices up to the highest strike."""


@dataclass(frozen=True, slots=True)
class Trade:
    """Some legs and what they cost. A credit is a cost below zero."""

    quantities: Quantities
    cost: Decimal


class Book:
    """The arithmetic on quantities, with the facts of one snapshot."""

    def __init__(self, facts: Mapping[UUID, Facts]) -> None:
        self._facts = facts

    def facts(self, instrument_id: UUID) -> Facts:
        found = self._facts.get(instrument_id)
        if found is None:
            raise UnknownValueError("Nothing is known of an instrument that is needed.")
        return found

    def group(self, instrument_id: UUID) -> UUID:
        """The share or future whose price moves this instrument."""
        item = self.facts(instrument_id).instrument
        return item.underlying_id if item.kind is Kind.OPTION and item.underlying_id else item.id

    def groups(self, held: Quantities) -> dict[UUID, dict[UUID, Decimal]]:
        found: dict[UUID, dict[UUID, Decimal]] = {}
        for item, quantity in held.items():
            if quantity:
                found.setdefault(self.group(item), {})[item] = quantity
        return found

    def trade(self, legs: tuple[Leg, ...], limit: Decimal | None) -> Trade:
        if limit is None:
            raise UnknownValueError("The order has no limit price.")
        sizes = {leg.instrument_id: signed(leg) for leg in legs}
        multipliers = {self.facts(item).instrument.multiplier for item in sizes}
        if len(multipliers) != 1:
            raise UnknownValueError("Legs with different contract sizes need separate orders.")
        count = signed(legs[0]) if len(legs) == 1 else Decimal(units_of(legs))
        return Trade(sizes, limit * count * multipliers.pop())

    def worst(self, held: Quantities) -> Worst:
        """For one group. A long option that ends before a short one does not protect it."""
        items = [(self.facts(item).instrument, quantity) for item, quantity in held.items() if quantity]
        sold = [item.expiry for item, quantity in items if item.right and item.expiry and quantity < 0]
        last = max(sold, default=None)
        counted = [
            (item, quantity)
            for item, quantity in items
            if quantity < 0 or last is None or item.right is None or (item.expiry and item.expiry >= last)
        ]
        slope = sum((q * i.multiplier for i, q in counted if i.right is not Right.PUT), ZERO)
        prices = {ZERO} | {i.strike for i, _ in counted if i.strike is not None}
        lowest = min(sum((q * self._payoff(i, price) for i, q in counted), ZERO) for price in prices)
        return Worst(max(-slope, ZERO), lowest)

    def _payoff(self, item: Instrument, price: Decimal) -> Decimal:
        if item.kind is Kind.FUTURE:
            return (price - self.facts(item.id).middle) * item.multiplier
        if item.strike is None:
            return price * item.multiplier
        return _intrinsic(item, price) * item.multiplier

    def value(self, instrument_id: UUID, price: Decimal | None = None) -> Decimal:
        """The full value of one share or contract."""
        facts = self.facts(instrument_id)
        return (price or facts.middle) * facts.instrument.multiplier

    def exposure(self, held: Quantities) -> Decimal:
        """Of one group. Options count by their delta, and never for less than their price."""
        moved, paid = ZERO, ZERO
        for item, quantity in held.items():
            facts, value = self.facts(item), quantity * self.value(item)
            if facts.instrument.kind is Kind.OPTION:
                paid += abs(value)
                under = self.facts(self.group(item)).middle
                moved += quantity * _delta(facts) * under * facts.instrument.multiplier
            else:
                moved += value
        return max(abs(moved), paid)

    def loss_in_a_move(self, held: Quantities, move: Decimal) -> Decimal:
        """Of one group, for the worse direction. It is never more than the worst outcome."""
        loss = -min(self._change(held, move), self._change(held, -move))
        worst = self.worst(held)
        if not worst.uncovered:
            now = sum((q * self.value(i) for i, q in held.items() if not self._is_future(i)), ZERO)
            loss = min(loss, now - worst.lowest)
        return max(loss, ZERO)

    def _is_future(self, instrument_id: UUID) -> bool:
        return self.facts(instrument_id).instrument.kind is Kind.FUTURE

    def _change(self, held: Quantities, move: Decimal) -> Decimal:
        total = ZERO
        for item, quantity in held.items():
            facts, under = self.facts(item), self.facts(self.group(item)).middle
            step = under * move
            if facts.instrument.kind is Kind.OPTION:
                step = _option_step(facts, under, step, long=quantity > 0)
            total += quantity * step * facts.instrument.multiplier
        return total


def _intrinsic(item: Instrument, price: Decimal) -> Decimal:
    strike = item.strike or ZERO
    return max(price - strike if item.right is Right.CALL else strike - price, ZERO)


def _delta(facts: Facts) -> Decimal:
    delta = facts.delta
    if delta is None or not delta.is_finite() or abs(delta) > 1:
        raise UnknownValueError(f"The delta of {facts.instrument.symbol} is missing or impossible.")
    return delta


def _option_step(facts: Facts, under: Decimal, step: Decimal, *, long: bool) -> Decimal:
    """Of two estimates, by delta and gamma and by the value at expiry, the worse one for us counts."""
    price, gamma = facts.middle, known(facts.gamma, "gamma", zero=True)
    estimates = (
        price + _delta(facts) * step + gamma * step * step / 2,
        _intrinsic(facts.instrument, under + step),
    )
    return max(min(estimates) if long else max(estimates), ZERO) - price


def plus(*parts: Quantities) -> dict[UUID, Decimal]:
    total: dict[UUID, Decimal] = {}
    for part in parts:
        for item, quantity in part.items():
            total[item] = total.get(item, ZERO) + quantity
    return total


class Case:
    """One order against one snapshot, for any size up to the one that was asked for."""

    def __init__(self, intent: OrderIntent, snapshot: RiskSnapshot) -> None:
        self.intent, self.snapshot = intent, snapshot
        self.book = Book(snapshot.facts)
        self.units = units_of(intent.legs)
        self.others = tuple(order for order in snapshot.working if order.intent_id != intent.intent_id)

    @property
    def equity(self) -> Decimal:
        return known(self.snapshot.equity, "account value")

    def legs(self, units: int) -> tuple[Leg, ...]:
        return scaled(self.intent, units).legs

    def trade(self, units: int) -> Trade:
        return self.book.trade(self.legs(units), self.intent.limit_price)

    def working(self, *, opening: bool | None = None) -> dict[UUID, Decimal]:
        legs = [leg for order in self.others for leg in order.legs]
        chosen = [leg for leg in legs if opening is None or leg.opens_position is opening]
        return plus(*({leg.instrument_id: signed(leg)} for leg in chosen))

    def before(self) -> tuple[dict[UUID, Decimal], ...]:
        """Working orders may fill or not, so both are looked at. Exits never count as done."""
        held = plus(self.snapshot.positions)
        return (held, plus(held, self.working(opening=True)))

    def after(self, units: int) -> list[dict[UUID, Decimal]]:
        new = self.trade(units).quantities
        return [plus(held, new) for held in self.before()]

    def value(self, units: int) -> Decimal:
        """What is bought and sold together, at the limit or the middle price, whichever is higher."""
        legs, limit = self.legs(units), self.intent.limit_price
        if len(legs) == 1 and limit is not None:
            price = max(limit, self.book.facts(legs[0].instrument_id).middle)
            return legs[0].quantity * self.book.value(legs[0].instrument_id, price)
        return sum((leg.quantity * self.book.value(leg.instrument_id) for leg in legs), ZERO)

    def closable(self, leg: Leg) -> Decimal:
        """What is still held on the other side, and is not being closed already."""
        held = self.snapshot.positions.get(leg.instrument_id, ZERO)
        if held * signed(leg) >= 0:
            return ZERO
        closing = [
            other.quantity
            for order in self.others
            for other in order.legs
            if other.instrument_id == leg.instrument_id
            and other.side is leg.side
            and not other.opens_position
        ]
        return max(abs(held) - sum(closing, ZERO), ZERO)

    def reduces_risk(self) -> bool:
        """True only if every leg closes something and the worst outcome does not get worse."""
        legs = self.intent.legs
        if any(leg.opens_position or leg.quantity > self.closable(leg) for leg in legs):
            return False
        if len(legs) == 1 and legs[0].side is Side.BUY:
            return True  # a smaller short position is always less risk
        trade = self.trade(self.units)
        held = plus(self.snapshot.positions, self.working())
        before, after = self.book.groups(held), self.book.groups(plus(held, trade.quantities))
        touched = {self.book.group(leg.instrument_id) for leg in legs}
        if len(touched) != 1:
            return False
        key = touched.pop()
        old, new = self.book.worst(before.get(key, {})), self.book.worst(after.get(key, {}))
        if old.uncovered != new.uncovered:
            return new.uncovered < old.uncovered
        lowest = new.lowest - trade.cost
        return lowest > old.lowest if len(legs) > 1 else lowest >= old.lowest

    def loss(self, units: int) -> Decimal | None:
        """The most this order can lose by itself. None means that there is no end to it."""
        trade = self.trade(units)
        kinds = {self.book.facts(item).instrument.kind for item in trade.quantities}
        if self.snapshot.planned_loss is not None and Kind.OPTION not in kinds:
            return known(self.snapshot.planned_loss, "planned loss") * units
        return max_loss(self.book, trade, self.before())


def max_loss(book: Book, trade: Trade, held: Iterable[Quantities]) -> Decimal | None:
    """By itself, or together with what covers it, such as shares under a sold call."""
    groups = book.groups(trade.quantities)
    alone = [book.worst(group) for group in groups.values()]
    if not any(worst.uncovered for worst in alone):
        return max(trade.cost - sum((worst.lowest for worst in alone), ZERO), ZERO)
    losses = []
    for part in held:
        old, new = book.groups(part), book.groups(plus(part, trade.quantities))
        change = trade.cost
        for key in groups:
            before, after = book.worst(old.get(key, {})), book.worst(new.get(key, {}))
            if after.uncovered:
                return None
            change += before.lowest - after.lowest
        losses.append(change)
    return max(*losses, ZERO)
