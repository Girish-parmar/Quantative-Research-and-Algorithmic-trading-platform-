"""Works out costs from the price lists in `schedules`. All amounts are US dollars."""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from pathlib import Path

from pydantic import ValidationError

from quantdesk.core.domain import Side
from quantdesk.core.money import CENT
from quantdesk.costs.errors import CostError
from quantdesk.costs.models import (
    Basis,
    CostLine,
    Fee,
    HoldingCost,
    HoldingRate,
    OrderCosts,
    Period,
    Rounding,
    Schedule,
)
from quantdesk.instruments.models import Instrument, Kind, OptionName

SCHEDULES = Path(__file__).with_name("schedules")
_GOOD_FOR = timedelta(days=92)
"""After this time the pages must be checked again. Until then, the costs are marked as guessed."""


def _is_guess(checked: date, first: date, day: date) -> bool:
    return day < first or day > checked + _GOOD_FOR


class CostService:
    def __init__(self, schedules: Mapping[str, Schedule]) -> None:
        self._schedules = schedules

    @classmethod
    def load(cls, directory: Path = SCHEDULES) -> "CostService":
        """A mistake in a price list stops the start."""
        found = {}
        for path in sorted(directory.glob("*.json")):
            try:
                schedule = Schedule.model_validate_json(path.read_text(encoding="utf-8"))
            except ValidationError as error:
                first = error.errors(include_url=False)[0]
                place = ".".join(map(str, first["loc"]))
                raise CostError(
                    f"The price list {path.name} has a mistake: {place}: {first['msg']}"
                ) from None
            found[schedule.broker] = schedule
        return cls(found)

    def fees(self, broker: str) -> tuple[Fee, ...]:
        return self._schedule(broker).fees

    def _schedule(self, broker: str) -> Schedule:
        if broker not in self._schedules:
            raise CostError(f"There is no price list for {broker}.")
        return self._schedules[broker]

    def order(
        self, broker: str, item: Instrument, side: Side, quantity: Decimal, price: Decimal, day: date
    ) -> OrderCosts:
        """The costs of one order that fills at this price. `day` is the trading day in New York."""
        if quantity <= 0 or item.currency != "USD":
            raise CostError("Costs need a quantity above zero and a price in US dollars.")
        fees = self._fees_for(broker, item)
        # A negative price, as some futures have had, still changes hands.
        value = quantity * abs(price) * item.multiplier
        units = {
            Basis.UNIT: quantity,
            Basis.VALUE: value,
            Basis.SHARE_EQUIVALENT: quantity * item.multiplier,
        }
        lines, guessed = [], []
        for fee in fees:
            if fee.unverified or fee.side not in {None, side}:
                continue
            period = _period(fee, day)
            lines.append(CostLine(fee.id, fee.name, period.amount(units[fee.basis], price, value)))
            if _is_guess(fee.checked, fee.periods[0].start, day):
                guessed.append(fee.id)
        missing = tuple(fee.id for fee in fees if fee.unverified and fee.side in {None, side})
        return OrderCosts(broker, tuple(lines), missing, tuple(guessed))

    def _fees_for(self, broker: str, item: Instrument) -> list[Fee]:
        fees = [fee for fee in self._schedule(broker).fees if item.kind in fee.kinds]
        if not fees:
            raise CostError(f"{broker} has no price for a {item.kind}.")
        if item.kind is Kind.OPTION:
            root = OptionName.parse(item.symbol).root
            if any(root in fee.not_for for fee in fees):
                raise CostError(f"The price list has no fees for {root} options of {broker}.")
        return fees

    def total(self, orders: Sequence[OrderCosts]) -> Decimal:
        """What one account pays for all its orders of one day, as the broker rounds it."""
        brokers = {order.broker for order in orders}
        if not brokers:
            return Decimal(0)
        if len(brokers) > 1:
            raise CostError("Each broker rounds in its own way. Ask for one total per broker.")
        by_fee: dict[str, Decimal] = {}
        for line in (line for order in orders for line in order.lines):
            by_fee[line.fee] = by_fee.get(line.fee, Decimal(0)) + line.amount
        if self._schedule(brokers.pop()).rounding is Rounding.EACH_FEE_UP:
            return sum((a.quantize(CENT, rounding=ROUND_CEILING) for a in by_fee.values()), Decimal(0))
        return sum(by_fee.values(), Decimal(0)).quantize(CENT, rounding=ROUND_HALF_UP)

    def margin_interest(self, broker: str, loan: Decimal, day: date, *, days: int = 1) -> HoldingCost:
        """The loan is the money borrowed at the end of the day. A Friday counts three days."""
        rate = self._schedule(broker).margin
        limits = [*(tier.above for tier in rate.tiers[1:]), None]
        yearly = Decimal(0)
        for tier, limit in zip(rate.tiers, limits, strict=True):
            part = min(loan, limit) if limit is not None else loan
            yearly += max(part - tier.above, Decimal(0)) * tier.rate
        return _holding(yearly, rate, day, days)

    def borrow_fee(
        self, broker: str, shares: Decimal, price: Decimal, yearly_rate: Decimal, day: date, *, days: int = 1
    ) -> HoldingCost:
        """For shares sold short. The broker's rate for the share changes daily, so the caller brings it."""
        rate = self._schedule(broker).borrow
        lots = (shares / rate.round_lot).to_integral_value(rounding=ROUND_CEILING)
        return _holding(lots * rate.round_lot * price * yearly_rate, rate, day, days)


def _period(fee: Fee, day: date) -> Period:
    """The period of this day. Before the first one, the first one is used and marked as a guess."""
    return next((period for period in reversed(fee.periods) if period.start <= day), fee.periods[0])


def _holding(yearly: Decimal, rate: HoldingRate, day: date, days: int) -> HoldingCost:
    amount = (yearly * days / rate.days_in_year).quantize(CENT, rounding=ROUND_HALF_UP)
    return HoldingCost(amount, bool(rate.unverified) or _is_guess(rate.checked, rate.checked, day))
