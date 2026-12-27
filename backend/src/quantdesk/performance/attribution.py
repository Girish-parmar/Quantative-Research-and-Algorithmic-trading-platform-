"""Where the profit came from: which strategy, which costs, and which Greek."""

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from quantdesk.performance.errors import PerformanceError
from quantdesk.performance.models import GreekPoint, GreekSplit, Part, Split
from quantdesk.portfolio.models import ZERO, AccountValue, Book, Saved

_YEAR = 365.0 * 86_400


def by_strategy(history: Iterable[Saved], value: AccountValue) -> Split:
    """All parts together are exactly the account value minus the deposits."""
    sums: dict[UUID | None, dict[Book, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    account: dict[Book, Decimal] = defaultdict(Decimal)
    for saved in history:
        for entry in saved.change.entries:
            if entry.holder is None:
                account[entry.book] += entry.amount
            else:
                sums[entry.holder.strategy_version_id][entry.book] += entry.amount
    opened: dict[UUID | None, Decimal | None] = defaultdict(Decimal)
    for held in value.held:
        key = held.holder.strategy_version_id
        before = opened[key]
        opened[key] = None if before is None or held.open_profit is None else before + held.open_profit
    parts = tuple(
        Part(
            strategy_version_id=key,
            closed_profit=-books[Book.TRADING_PROFIT],
            open_profit=opened[key],
            dividends=-books[Book.DIVIDENDS],
            fees=books[Book.FEES],
            corrections=-books[Book.CORRECTIONS],
        )
        for key, books in sorted(sums.items(), key=lambda pair: str(pair[0]))
    )
    interest, fees = -account[Book.INTEREST], account[Book.FEES]
    corrections = -account[Book.CORRECTIONS]
    total: Decimal | None = interest - fees + corrections
    for part in parts:
        total = None if total is None or part.total is None else total + part.total
    costs = fees - interest + sum((part.fees for part in parts), ZERO)
    return Split(parts, interest, fees, corrections, None if total is None else total + costs, total)


def by_greek(before: GreekPoint, after: GreekPoint) -> GreekSplit:
    """The change of the value between two moments without a trade in between.

    It uses the Greeks of the first moment, so it is good for a day and bad for a month.
    """
    if after.at <= before.at:
        raise PerformanceError("The second moment must be later.")
    move, change = after.price - before.price, after.volatility - before.volatility
    delta = before.delta * move
    gamma = before.gamma * move**2 / 2
    vega = before.vega * change
    theta = before.theta * (after.at - before.at).total_seconds() / _YEAR
    return GreekSplit(delta, gamma, vega, theta, after.value - before.value - delta - gamma - vega - theta)
