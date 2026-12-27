"""What each broker and account can do. An order outside of it is refused before it is sent."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from quantdesk.brokers.errors import BrokerRejectedError
from quantdesk.brokers.models import BrokerOrder
from quantdesk.core.domain import Leg, Side
from quantdesk.instruments.models import Instrument, Kind


@dataclass(frozen=True, slots=True)
class Capabilities:
    kinds: frozenset[Kind]
    most_legs: int
    """How many legs one combined order may have. 1 means that there are no combined orders."""
    can_replace: bool
    can_short: bool
    longest_client_id: int
    notes: tuple[str, ...] = ()

    def as_record(self) -> dict[str, object]:
        return {
            "kinds": sorted(self.kinds),
            "most_legs": self.most_legs,
            "can_replace": self.can_replace,
            "can_short": self.can_short,
            "notes": list(self.notes),
        }


def refuse_impossible(
    can: Capabilities,
    legs: tuple[Leg, ...],
    limit: Decimal | None,
    items: Mapping[UUID, Instrument],
    client_order_id: str,
) -> None:
    """Every adapter asks this before it sends."""
    problem = ""
    kinds = {items[leg.instrument_id].kind for leg in legs}
    if limit is None or not limit.is_finite():
        problem = "Every order needs a limit price."
    elif len(client_order_id) > can.longest_client_id:
        problem = "The order ID is too long for this broker."
    elif not kinds <= can.kinds:
        names = ", ".join(sorted(kinds - can.kinds))
        problem = f"This account cannot trade: {names}."
    elif len(legs) > can.most_legs:
        problem = f"This account takes at most {can.most_legs} legs in one order."
    elif len(legs) == 1 and limit <= 0:
        problem = "The limit price must be above zero."
    elif any(leg.quantity != leg.quantity.to_integral_value() for leg in legs):
        problem = "Only whole shares and contracts can be ordered."
    if problem:
        raise BrokerRejectedError(problem)


def reducing(
    held: Decimal, working: Iterable[BrokerOrder], instrument_id: UUID, wanted: Decimal
) -> tuple[Side, Decimal]:
    """The side and size that bring a position closer to zero. What is already leaving is left alone."""
    side = Side.SELL if held > 0 else Side.BUY
    leaving = sum(
        (
            leg.quantity - done
            for order in working
            for leg, done in zip(order.legs, order.filled, strict=True)
            if order.is_open and leg.instrument_id == instrument_id and leg.side is side
        ),
        Decimal(0),
    )
    quantity = min(wanted, abs(held) - leaving)
    if quantity <= 0:
        raise BrokerRejectedError("There is nothing left to close in this position.")
    return side, quantity
