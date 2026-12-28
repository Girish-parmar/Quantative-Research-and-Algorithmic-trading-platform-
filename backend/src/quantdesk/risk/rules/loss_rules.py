"""Rules that stop new entries after losses, after too many orders, or in an emergency."""

from quantdesk.core.config import LossLimits
from quantdesk.risk.errors import UnknownValueError
from quantdesk.risk.models import Case, known
from quantdesk.risk.rules.order_rules import YesOrNo


class BlockedRule(YesOrNo):
    name = "blocked"

    def problem(self, case: Case) -> str:
        return " ".join(case.snapshot.blocked)


class DailyLossRule(YesOrNo):
    name = "daily_loss"

    def __init__(self, limits: LossLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        start = known(case.snapshot.day_start_equity, "account value at the start of the day")
        if start - case.equity >= self._limits.max_daily_loss * start:
            return "The daily loss limit is reached. New entries stop until tomorrow."
        return ""


class DrawdownRule(YesOrNo):
    name = "drawdown"

    def __init__(self, limits: LossLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        peak = known(case.snapshot.peak_equity, "highest account value")
        if peak - case.equity >= self._limits.max_drawdown * peak:
            return "The account has fallen too far from its highest value. New entries stop."
        return ""


class OrderRateRule(YesOrNo):
    name = "orders_per_minute"

    def __init__(self, limits: LossLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        count = _count(case.snapshot.orders_last_minute)
        return "Too many orders in one minute." if count >= self._limits.max_orders_per_minute else ""


class EntryCountRule(YesOrNo):
    name = "entries_per_day"

    def __init__(self, limits: LossLimits) -> None:
        self._limits = limits

    def problem(self, case: Case) -> str:
        count, most = _count(case.snapshot.entries_today), self._limits.max_entries_per_strategy_per_day
        return "This strategy has opened enough positions today." if count >= most else ""


def _count(value: object) -> int:
    if not isinstance(value, int) or value < 0:
        raise UnknownValueError("The number of orders is missing.")
    return value
