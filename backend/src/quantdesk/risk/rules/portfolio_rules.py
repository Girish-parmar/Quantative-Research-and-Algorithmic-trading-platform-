"""Rules for everything that is held together with the new order."""

from collections.abc import Callable, Iterable
from decimal import Decimal

from quantdesk.core.config import PortfolioLimits
from quantdesk.instruments.models import Kind
from quantdesk.risk.models import ZERO, Book, Case, Quantities, Trade, known, max_loss
from quantdesk.risk.rules.order_rules import Fitting

_MOVE = Decimal("0.10")


def _every_group(case: Case, units: int, measure: Callable[[Quantities], Decimal]) -> list[list[Decimal]]:
    """The measure of each group, once without and once with the working orders."""
    return [[measure(group) for group in case.book.groups(held).values()] for held in case.after(units)]


class CashRule(Fitting):
    name = "cash"
    reason = "There is not enough free cash. Working orders are counted."

    def fits(self, case: Case, units: int) -> bool:
        cash = known(case.snapshot.cash, "free cash", zero=True)
        fees = known(case.snapshot.fees_per_unit, "cost", zero=True)
        needed = _needed(case.book, case.trade(units), case.before())
        for order in case.others:
            opening = tuple(leg for leg in order.legs if leg.opens_position)
            if opening:
                trade = case.book.trade(opening, order.limit_price)
                needed += _needed(case.book, trade, [case.snapshot.positions])
        return needed + fees * units <= cash


def _needed(book: Book, trade: Trade, held: Iterable[Quantities]) -> Decimal:
    """A futures contract needs its margin, a short sale its full value, and options their worst loss."""
    kinds = {book.facts(item).instrument.kind for item in trade.quantities}
    if Kind.FUTURE in kinds:
        return _margin(book, trade.quantities) + max(trade.cost if len(kinds) > 1 else ZERO, ZERO)
    if Kind.OPTION not in kinds:
        return abs(trade.cost)
    loss = max_loss(book, trade, held)
    if loss is None:  # an endless loss: the rule for uncovered options decides, but it is never free
        loss = sum((abs(q) * book.value(book.group(i)) for i, q in trade.quantities.items()), ZERO)
    return max(loss, trade.cost)


def _margin(book: Book, held: Quantities) -> Decimal:
    return sum(
        (
            abs(quantity) * known(book.facts(item).margin, "margin")
            for item, quantity in held.items()
            if quantity and book.facts(item).instrument.kind is Kind.FUTURE
        ),
        ZERO,
    )


class PositionLimitRule(Fitting):
    name = "position_limit"
    reason = "Too much would be held of one instrument."

    def __init__(self, limits: PortfolioLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        largest = self._limits.max_position * case.equity
        touched = {case.book.group(leg.instrument_id) for leg in case.intent.legs}
        return all(
            case.book.exposure(group) <= largest
            for held in case.after(units)
            for key, group in case.book.groups(held).items()
            if key in touched
        )


class ExposureRule(Fitting):
    name = "total_exposure"
    reason = "Too much would be held in total."

    def __init__(self, limits: PortfolioLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        totals = [sum(parts, ZERO) for parts in _every_group(case, units, case.book.exposure)]
        return max(totals) <= self._limits.max_total_exposure * case.equity


class MarginRule(Fitting):
    name = "futures_margin"
    reason = "Too much money would be tied up in futures."

    def __init__(self, limits: PortfolioLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        largest = self._limits.max_futures_margin * case.equity
        return all(_margin(case.book, held) <= largest for held in case.after(units))


class MoveRule(Fitting):
    """Every underlying moves 10% against us at the same time, so nothing is offset between them."""

    name = "loss_in_a_move"
    reason = "A move of 10% against you would lose too much."

    def __init__(self, limits: PortfolioLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        found = _every_group(case, units, lambda group: case.book.loss_in_a_move(group, _MOVE))
        largest = self._limits.max_loss_in_10_percent_move * case.equity
        return max(sum(parts, ZERO) for parts in found) <= largest


class UndefinedRiskRule(Fitting):
    name = "undefined_risk"
    reason = "A sold option would have no end to its loss."

    def __init__(self, limits: PortfolioLimits) -> None:
        self._limits = limits

    def fits(self, case: Case, units: int) -> bool:
        if self._limits.allow_undefined_risk_options:
            return True
        touched = {case.book.group(leg.instrument_id) for leg in case.intent.legs}
        return not any(
            _sells_options(case.book, group) and case.book.worst(group).uncovered
            for held in case.after(units)
            for key, group in case.book.groups(held).items()
            if key in touched
        )


def _sells_options(book: Book, held: Quantities) -> bool:
    return any(q < 0 and book.facts(item).instrument.kind is Kind.OPTION for item, q in held.items())
