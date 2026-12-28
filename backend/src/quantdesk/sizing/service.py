"""Chooses a quantity. A missing or impossible number always gives zero, never a guess."""

from collections.abc import Mapping
from dataclasses import fields
from decimal import ROUND_FLOOR, Decimal

from quantdesk.core.domain import Signal
from quantdesk.core.money import InvalidAmountError, to_decimal
from quantdesk.sizing.errors import SizingError
from quantdesk.sizing.models import (
    FEWEST_TRADES,
    CappedKelly,
    FixedAmount,
    FixedQuantity,
    Method,
    RiskPerTrade,
    ShareOfEquity,
    Sized,
    SizingSnapshot,
    VolatilityTarget,
)

_METHODS: dict[str, type[Method]] = {
    "fixed_quantity": FixedQuantity,
    "fixed_amount": FixedAmount,
    "share_of_equity": ShareOfEquity,
    "volatility_target": VolatilityTarget,
    "risk_per_trade": RiskPerTrade,
    "capped_kelly": CappedKelly,
}
_ZERO = Decimal(0)


class _UnknownError(Exception):
    """A number that the method needs is missing. It never leaves this file."""


def read_method(data: Mapping[str, object]) -> Method:
    name = data.get("method")
    kind = _METHODS.get(name) if isinstance(name, str) else None
    if kind is None:
        raise SizingError(f"Choose a sizing method: {', '.join(_METHODS)}.")
    values = {key: value for key, value in data.items() if key != "method"}
    names = [field.name for field in fields(kind)]
    if set(values) != set(names):
        raise SizingError(f"{name} needs exactly: {', '.join(names)}.")
    try:
        exact = {key: to_decimal(value) for key, value in values.items()}
    except InvalidAmountError as error:
        raise SizingError(f"{name}: {error.message}") from None
    return kind(**exact)


def write_method(method: Method) -> dict[str, str]:
    name = next(name for name, kind in _METHODS.items() if isinstance(method, kind))
    return {"method": name} | {field.name: str(getattr(method, field.name)) for field in fields(method)}


class SizingService:
    def size(self, method: Method, signal: Signal, snapshot: SizingSnapshot) -> Sized:
        """A whole number of shares or contracts. The direction is the sign of the signal."""
        if not signal.known_at <= snapshot.as_of < signal.expires_at:
            return Sized(_ZERO, _ZERO, "the signal is not valid at this time")
        try:
            limits = _limits(snapshot)
            wanted = _whole(_wanted(method, snapshot) * abs(signal.value))
        except _UnknownError as error:
            return Sized(_ZERO, _ZERO, str(error))
        name, smallest = min(limits.items(), key=lambda item: item[1])
        if wanted <= smallest:
            return Sized(wanted, wanted, "")
        return Sized(smallest, wanted, f"made smaller by {name}")


def _whole(value: Decimal) -> Decimal:
    return max(value.to_integral_value(ROUND_FLOOR), _ZERO)


def _known(value: object, name: str, *, zero: bool = False) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or (not zero and value == 0):
        raise _UnknownError(f"the {name} is missing or impossible")
    return value


def _limits(item: SizingSnapshot) -> dict[str, Decimal]:
    """The largest quantity under each limit."""
    equity, cash = _known(item.equity, "equity"), _known(item.cash, "free cash")
    unit = _unit_value(item)
    cost = _known(item.cost_per_unit, "cost", zero=True)
    held = _known(item.held_value, "value already held", zero=True)
    order = _known(item.max_order_value, "limit for one order", zero=True)
    position = _known(item.max_position, "limit for one position", zero=True)
    share = _known(item.max_share_of_volume, "limit for the share of volume", zero=True)
    volume = _known(item.daily_volume, "daily volume")
    return {
        "the free cash": _most(cash, unit + cost),
        "the limit for one order": _most(order * equity, unit),
        "the limit for one position": _most(position * equity - held, unit),
        "the daily volume": _whole(share * volume),
    }


def _most(money: Decimal, unit: Decimal) -> Decimal:
    """How many units the money buys. A division can round up in its last digit, so it is checked."""
    quantity = _whole(money / unit)
    return quantity if quantity * unit <= max(money, _ZERO) else quantity - 1


def _unit_value(item: SizingSnapshot) -> Decimal:
    return _known(item.price, "price") * _known(item.multiplier, "multiplier")


def _wanted(method: Method, item: SizingSnapshot) -> Decimal:
    equity, unit = _known(item.equity, "equity"), _unit_value(item)
    match method:
        case FixedQuantity(quantity):
            return quantity
        case FixedAmount(amount):
            return amount / unit
        case ShareOfEquity(share):
            return equity * share / unit
        case VolatilityTarget(target):
            return equity * target / _known(item.volatility, "volatility") / unit
        case RiskPerTrade(risk):
            stop = _known(item.stop_distance, "distance to the stop")
            return equity * risk / (stop * _known(item.multiplier, "multiplier"))
        case CappedKelly(fraction, cap):
            return equity * min(_kelly(item) * fraction, cap) / unit


def _kelly(item: SizingSnapshot) -> Decimal:
    past = item.past_trades
    if past is None or past.count < FEWEST_TRADES:
        raise _UnknownError(f"fewer than {FEWEST_TRADES} closed trades are known")
    win, payoff = _known(past.win_rate, "share of wins"), _known(past.payoff, "average win")
    if win > 1:
        raise _UnknownError("the share of wins is impossible")
    edge = win - (1 - win) / payoff
    if edge <= 0:
        raise _UnknownError("the past trades show no edge")
    return edge
