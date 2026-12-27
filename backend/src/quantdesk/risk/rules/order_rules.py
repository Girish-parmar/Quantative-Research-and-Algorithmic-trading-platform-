"""Rules for the order itself: may it be sent at all, at this price, in this size?"""

from datetime import datetime, timedelta
from decimal import Decimal

from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import Leg, Mode, OrderIntent, Side
from quantdesk.instruments.models import Kind
from quantdesk.market_events.models import EventKind
from quantdesk.risk.errors import UnknownValueError
from quantdesk.risk.models import ZERO, Case, Outcome, RiskSnapshot, RuleResult, signed

_CLOCK_DIFFERENCE = timedelta(seconds=1)


class YesOrNo:
    """A rule that allows the whole order or nothing. `problem` is empty when all is well."""

    name = ""

    def problem(self, case: Case) -> str:
        raise NotImplementedError

    def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult:
        case = Case(intent, snapshot)
        problem = self.problem(case)
        if problem:
            return RuleResult(self.name, Outcome.REFUSE, 0, problem)
        return RuleResult(self.name, Outcome.ALLOW, case.units)


class Fitting:
    """A rule that looks for the largest size that fits."""

    name = ""
    reason = ""

    def fits(self, case: Case, units: int) -> bool:
        raise NotImplementedError

    def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult:
        case = Case(intent, snapshot)
        if self.fits(case, case.units):
            return RuleResult(self.name, Outcome.ALLOW, case.units)
        fits, too_large = 0, case.units
        while too_large - fits > 1:
            middle = (fits + too_large) // 2
            if self.fits(case, middle):
                fits = middle
            else:
                too_large = middle
        return RuleResult(self.name, Outcome.SHRINK if fits else Outcome.REFUSE, fits, self.reason)


class ModeRule(YesOrNo):
    name = "mode"

    def __init__(self, limits: RiskLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        if case.intent.mode is Mode.LIVE and not self._limits.live.enabled:
            return "Live trading is off."
        return ""


class PositionRule:
    """A closing leg needs something to close, and never goes through zero."""

    name = "position"

    def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult:
        if intent.account_id != snapshot.account_id:
            raise UnknownValueError("The snapshot belongs to another account.")
        case = Case(intent, snapshot)
        allowed = case.units
        for leg in intent.legs:
            if not leg.opens_position:
                allowed = min(allowed, int(case.closable(leg) // (leg.quantity / case.units)))
            elif snapshot.positions.get(leg.instrument_id, ZERO) * signed(leg) < 0:
                return RuleResult(
                    self.name, Outcome.REFUSE, 0, "The account holds the opposite. Close that position first."
                )
        if allowed == case.units:
            return RuleResult(self.name, Outcome.ALLOW, allowed)
        reason = "The order would close more than is held."
        return RuleResult(self.name, Outcome.SHRINK if allowed else Outcome.REFUSE, allowed, reason)


class DuplicateRule(YesOrNo):
    name = "duplicate"

    def problem(self, case: Case) -> str:
        intent = case.intent
        if any(order.sent and order.intent_id == intent.intent_id for order in case.snapshot.working):
            return "This order was already sent."
        shape = _shape(intent.legs)
        for order in case.others:
            if order.strategy_version_id == intent.strategy_version_id and _shape(order.legs) == shape:
                return "The same strategy already has the same order working."
        return ""


def _shape(legs: tuple[Leg, ...]) -> frozenset[tuple[object, ...]]:
    return frozenset((leg.instrument_id, leg.side, leg.opens_position) for leg in legs)


class PriceRule(YesOrNo):
    """The order has a limit near a fresh middle price."""

    name = "price"

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        limit = case.intent.limit_price
        if limit is None:
            return "The order has no limit price. Market orders are not allowed."
        legs = case.legs(1)
        if len(legs) == 1 and limit <= 0:
            return "The limit price must be above zero."
        facts = [case.book.facts(leg.instrument_id) for leg in legs]
        middles = [item.middle for item in facts]
        if any(self._is_old(case, leg) for leg in legs):
            return "A price is too old."
        if len(legs) == 1:
            net = middles[0]
        else:
            net = sum((signed(leg) * middle for leg, middle in zip(legs, middles, strict=True)), ZERO)
        if abs(limit - net) > self._limits.max_price_distance * abs(net):
            return "The limit price is too far from the current middle price."
        return ""

    def _is_old(self, case: Case, leg: Leg) -> bool:
        return is_old(case, case.book.facts(leg.instrument_id).known_at, self._limits)


def is_old(case: Case, known_at: datetime, limits: OrderLimits) -> bool:
    age = case.snapshot.as_of - known_at
    return not -_CLOCK_DIFFERENCE <= age <= timedelta(seconds=limits.max_price_age_seconds)


class FreshPricesRule(YesOrNo):
    """New risk needs a fresh price of everything that is held too."""

    name = "fresh_prices"

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        items = {item for held in case.after(case.units) for item, quantity in held.items() if quantity}
        items |= {case.book.group(item) for item in items}
        old = [item for item in items if is_old(case, case.book.facts(item).known_at, self._limits)]
        return "The price of something that is held is too old." if old else ""


class EligibilityRule(YesOrNo):
    name = "eligibility"

    def __init__(self, limits: RiskLimits) -> None:
        self._limits = limits.eligibility

    def problem(self, case: Case) -> str:
        for leg in case.intent.legs:
            item = case.book.facts(leg.instrument_id).instrument
            under = case.book.facts(case.book.group(item.id)).instrument
            if item.kind is Kind.OPTION and not self._limits.options_confirmed:
                return "Options are blocked until you confirm that you may trade them."
            if Kind.FUTURE in {item.kind, under.kind} and not self._limits.futures_confirmed:
                return "Futures are blocked until you confirm that you may trade them."
            if item.currency != "USD":
                return "Only instruments in US dollars can be traded."
            if not item.is_valid(case.snapshot.as_of) or item.is_expired(case.snapshot.as_of):
                return f"{item.symbol} cannot be traded any more."
            if item.adjusted:
                return f"{item.symbol} is a changed contract, so its value cannot be checked."
        return ""


class RestrictionRule(YesOrNo):
    name = "restrictions"

    def problem(self, case: Case) -> str:
        restrictions = case.snapshot.restrictions
        if restrictions is None:
            raise UnknownValueError("Trading halts were not looked up.")
        for leg in case.intent.legs:
            if leg.instrument_id not in restrictions:
                raise UnknownValueError("Trading halts were not looked up.")
            active = restrictions[leg.instrument_id]
            if EventKind.HALT in active:
                return "Trading is halted."
            if EventKind.BROKER in active:
                return "The broker does not accept new positions in it."
            kind = case.book.facts(leg.instrument_id).instrument.kind
            if EventKind.SHORT_SALE in active and leg.side is Side.SELL and kind in {Kind.SHARE, Kind.ETF}:
                return "New short positions are not allowed in it now."
        return ""


class SpreadRule(YesOrNo):
    name = "option_spread"

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        for leg in case.intent.legs:
            facts = case.book.facts(leg.instrument_id)
            if facts.instrument.kind is not Kind.OPTION:
                continue
            middle = facts.middle
            width = (facts.ask or ZERO) - (facts.bid or ZERO)
            if width > self._limits.max_option_spread * middle:
                return "The bid and ask of an option are too far apart."
        return ""


class OrderValueRule(Fitting):
    name = "order_value"
    reason = "The order is larger than your limit for one order."

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        return case.value(units) * case.snapshot.whole <= self._limits.max_order_value * case.equity


class LossPerTradeRule(Fitting):
    name = "loss_per_trade"
    reason = "The order can lose more than your limit for one trade."

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        loss = case.loss(units)
        return (
            loss is not None and loss * case.snapshot.whole <= self._limits.max_loss_per_trade * case.equity
        )


class VolumeRule(Fitting):
    name = "daily_volume"
    reason = "The order is too large for the daily volume."

    def __init__(self, limits: OrderLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        return all(self._leg_fits(case, leg) for leg in case.legs(units))

    def _leg_fits(self, case: Case, leg: Leg) -> bool:
        volume = case.book.facts(leg.instrument_id).daily_volume
        if volume is None or not volume.is_finite() or volume < 0:
            raise UnknownValueError("The daily volume is missing.")
        working: list[Decimal] = [
            other.quantity
            for order in case.others
            for other in order.legs
            if other.instrument_id == leg.instrument_id
        ]
        return (
            leg.quantity * case.snapshot.whole + sum(working, ZERO)
            <= self._limits.max_share_of_daily_volume * volume
        )
