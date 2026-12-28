"""Ways to enter a position in several orders. Every step follows from the saved orders and the clock alone.

One order at a time: the next part waits until the one before has ended and its trades are in the ledger. So
all parts together never trade more than the whole. Exits are never split, because they protect.

- limit chase: begins in the middle and goes to the price that is shown, one step with each new order
- TWAP: equal parts, spread evenly over the time
- VWAP: spread like the usual volume at this time of the day
- tranches: the next part only follows if the one before was filled completely

TWAP and VWAP are the usual names for "time-weighted" and "volume-weighted average price".
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from quantdesk.core.domain import Leg, OrderState, Side
from quantdesk.execution.errors import NoOrderError
from quantdesk.execution.models import ZERO, Span, Wanted
from quantdesk.orders.models import Part, SavedOrder
from quantdesk.risk.models import Facts, signed, units_of
from quantdesk.strategies.schema import Execution

S = OrderState
_NEW_YORK = ZoneInfo("America/New_York")
_PRICE_LIMIT = Decimal("0.01")
_LONGEST = 60
"""Seconds that one part may wait at the broker. An exit cannot begin while it does."""
_SLACK = 10
"""Seconds for each cancelled order until the next one goes out (my choices)."""
_FEWEST_DAYS = 5
_REFUSED = frozenset({S.RISK_REFUSED, S.DECLINED, S.REJECTED, S.NOT_RECEIVED})


@dataclass(frozen=True, slots=True)
class Next:
    """`units` is zero while it waits, and when it is over."""

    number: int = 0
    units: int = 0
    over: bool = False


_WAIT, _OVER = Next(), Next(over=True)


# ---- time and quantity ----


def begin(rule: Execution, step_id: UUID, wanted: Wanted, now: datetime, closes: datetime) -> Part:
    slices, units = rule.slices or 1, units_of(wanted.legs)
    if rule.method == "limit_chase":
        lives = rule.seconds_between
        lasts = (rule.max_revisions + 1) * (lives + _SLACK)
    elif rule.method == "tranches":
        lives = _LONGEST
        lasts = slices * (max(rule.seconds_between, lives) + _SLACK)
    else:
        lasts = (rule.duration_minutes or 1) * 60
        lives = min(_LONGEST, lasts // slices)
    leeway = abs(wanted.limit_price) * (rule.price_limit_pct or _PRICE_LIMIT)
    limit = wanted.limit_price + (leeway if _pays_up(wanted.legs) else -leeway)
    ends = min(now + timedelta(seconds=lasts), closes)
    return Part(step_id, 1, units, limit, now, ends, min(lives, _LONGEST))


def first_units(rule: Execution, part: Part, weights: Sequence[Decimal]) -> int:
    return part.units if rule.method == "limit_chase" else _due(part.units, 1, weights)


def next_part(
    rule: Execution,
    orders: Sequence[SavedOrder],
    unsettled: Collection[str],
    now: datetime,
    weights: Sequence[Decimal],
) -> Next:
    """`orders` are all parts so far, in their order."""
    last = orders[-1]
    part = last.part
    if part is None:
        return _OVER
    if any(order.is_open or order.id in unsettled for order in orders):
        return _WAIT
    done = sum(order.units_done for order in orders)
    refused = any(order.state in _REFUSED for order in orders)
    if refused or done >= part.units or now >= part.ends_at:
        return _OVER
    number, slices = part.number + 1, len(weights)
    if rule.method == "limit_chase":
        return Next(number, part.units - done) if number <= rule.max_revisions + 1 else _OVER
    if rule.method == "tranches":
        if last.left or number > slices:
            return _OVER
        if now - last.created_at < timedelta(seconds=rule.seconds_between):
            return _WAIT
    else:
        length = timedelta(minutes=rule.duration_minutes or 1) / slices
        number = min((now - part.began_at) // length + 1, slices)
        if number <= part.number:
            return _WAIT
    return Next(number, max(_due(part.units, number, weights) - done, 0))


def equal(slices: int) -> tuple[Decimal, ...]:
    return (Decimal(1),) * slices


def usual_volume(spans: Sequence[Span], began: datetime, minutes: int, slices: int) -> tuple[Decimal, ...]:
    """The volume of past days at the time of day of each part. Every part counts at least a little."""
    if len({span.start.astimezone(_NEW_YORK).date() for span in spans}) < _FEWEST_DAYS:
        raise NoOrderError("The usual volume of the day is not known. Download more bars first.")
    start, length = _minute(began), Decimal(minutes) / slices
    weights = []
    for number in range(slices):
        left, right = start + number * length, start + (number + 1) * length
        weights.append(sum((_inside(span, left, right) for span in spans), ZERO))
    total = sum(weights, ZERO)
    if total <= 0:
        raise NoOrderError("There was no volume at this time of the day.")
    return tuple(weights)


def _inside(span: Span, left: Decimal, right: Decimal) -> Decimal:
    first, last = _minute(span.start), _minute(span.start) + _length(span)
    both = min(last, right) - max(first, left)
    return span.volume * both / _length(span) if both > 0 else ZERO


def _length(span: Span) -> Decimal:
    return Decimal((span.end - span.start) // timedelta(seconds=1)) / 60


def _minute(moment: datetime) -> Decimal:
    local = moment.astimezone(_NEW_YORK)
    return Decimal(local.hour * 60 + local.minute) + Decimal(local.second) / 60


def _due(units: int, number: int, weights: Sequence[Decimal]) -> int:
    """How much of the whole should be there after this part."""
    if number >= len(weights):
        return units
    share = sum(weights[:number], ZERO) / sum(weights, ZERO)
    return min(int((units * share).to_integral_value(ROUND_CEILING)), units)


# ---- the next order ----


def order_id(part: Part, number: int) -> UUID:
    """The same part always has the same ID, so it cannot be sent twice."""
    return part.of if number == 1 else uuid5(part.of, str(number))


def legs_for(legs: Sequence[Leg], units: int) -> tuple[Leg, ...]:
    whole = units_of(tuple(legs))
    return tuple(replace(leg, quantity=leg.quantity / whole * units) for leg in legs)


def price_for(
    rule: Execution, part: Part, legs: Sequence[Leg], shown: Decimal, facts: Mapping[UUID, Facts]
) -> Decimal | None:
    """`shown` is the worst price that is shown now. None if the price limit does not allow it."""
    up, price = _pays_up(legs), shown
    if rule.method == "limit_chase" and part.number <= rule.max_revisions:
        middle = _middle(legs, facts)
        tick = min(facts[leg.instrument_id].instrument.tick_size for leg in legs)
        price = middle + (shown - middle) * (part.number - 1) / rule.max_revisions
        price = (price / tick).to_integral_value(ROUND_CEILING if up else ROUND_FLOOR) * tick
    too_far = price > part.limit if up else price < part.limit
    return None if too_far else price


def _pays_up(legs: Sequence[Leg]) -> bool:
    """True if a higher price is the worse one. Several legs have one net price."""
    return len(legs) > 1 or legs[0].side is Side.BUY


def _middle(legs: Sequence[Leg], facts: Mapping[UUID, Facts]) -> Decimal:
    if len(legs) == 1:
        return facts[legs[0].instrument_id].middle
    total = sum((signed(leg) * facts[leg.instrument_id].middle for leg in legs), ZERO)
    return total / units_of(tuple(legs))
