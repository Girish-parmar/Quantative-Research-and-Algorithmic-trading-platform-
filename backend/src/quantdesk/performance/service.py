"""Reports about an account, and the value of each account after every trading day."""

import logging
from collections.abc import Sequence
from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import TradingCalendar
from quantdesk.core.errors import AppError
from quantdesk.core.logging import log_event
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.performance.attribution import by_strategy
from quantdesk.performance.metrics import measure
from quantdesk.performance.models import ClosedTrade, DayValue, Excursion, Report, Trade
from quantdesk.performance.ports import Accounts, PriceHistory
from quantdesk.performance.repository import PerformanceRepository
from quantdesk.performance.trades import excursion, find_trades, summarise
from quantdesk.portfolio.models import SavedValue

_LOGGER = logging.getLogger(__name__)
_NEW_YORK = ZoneInfo("America/New_York")
_SETTLE = timedelta(minutes=15)
"""After the close, so that the last fills and prices have arrived."""
_LOOK_BACK = timedelta(days=7)


def by_day(values: Sequence[SavedValue]) -> list[DayValue]:
    """The last value of each New York day."""
    found = {}
    for item in values:
        day = item.at.astimezone(_NEW_YORK).date()
        found[day] = DayValue(day, float(item.equity), float(item.deposits))
    return list(found.values())


class PerformanceService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        calendar: TradingCalendar,
        portfolio: Accounts,
        instruments: InstrumentReader,
        prices: PriceHistory,
    ) -> None:
        self._database = database
        self._clock = clock
        self._calendar = calendar
        self._portfolio = portfolio
        self._instruments = instruments
        self._prices = prices

    async def report(
        self, account_id: UUID, *, risk_free: float = 0.0, strategy_version_id: UUID | None = None
    ) -> Report:
        """With a strategy, the numbers about trades are only for that one."""
        value = await self._portfolio.value(account_id)
        history = await self._portfolio.history(account_id)
        trades = find_trades(history)
        if strategy_version_id is not None:
            trades = [trade for trade in trades if trade.strategy_version_id == strategy_version_id]
        return Report(
            account_id=account_id,
            as_of=value.as_of,
            metrics=measure(by_day(await self._portfolio.values(account_id)), risk_free),
            trades=summarise(trades),
            split=by_strategy(history, value),
        )

    async def days(self, account_id: UUID) -> list[tuple[date, SavedValue | None]]:
        """Every trading day between the first and the last saved value. A day without one stays empty."""
        await self._portfolio.account(account_id)
        values = await self._portfolio.values(account_id)
        if not values:
            return []
        saved = {item.at.astimezone(_NEW_YORK).date(): item for item in values}
        sessions = self._calendar.sessions(values[0].at - timedelta(days=1), values[-1].at)
        days = saved.keys() | {session.day for session in sessions if session.day >= min(saved)}
        return [(day, saved.get(day)) for day in sorted(days)]

    async def closed_trades(self, account_id: UUID, *, newest: int = 100) -> list[ClosedTrade]:
        """The newest first. A trade without saved prices has no best and worst moment."""
        trades = [
            trade for trade in find_trades(await self._portfolio.history(account_id)) if trade.closed_at
        ]
        trades = sorted(trades, key=lambda trade: trade.closed_at or trade.opened_at, reverse=True)[:newest]
        async with self._database.transaction() as session:
            known = await PerformanceRepository(session).excursions(trades)
        new: dict[tuple[UUID, int], Excursion] = {}
        for trade in trades:
            if trade.id not in known and (found := await self._excursion(trade)) is not None:
                new[trade.id, trade.last_number] = known[trade.id] = found
        async with self._database.transaction() as session:
            await PerformanceRepository(session).add(new)
        return [ClosedTrade(trade, known.get(trade.id)) for trade in trades]

    async def _excursion(self, trade: Trade) -> Excursion | None:
        end = trade.closed_at or self._clock.now()
        bars = {item: await self._prices.bars(item, trade.opened_at, end) for item in trade.instruments}
        sizes = {
            item: (await self._instruments.get(item, end)).multiplier for item in sorted(trade.instruments)
        }
        return excursion(trade, bars, sizes)

    async def close_day(self) -> list[SavedValue]:
        """Save the value of every account once for each trading day, between the close and the next open."""
        now = self._clock.now()
        done = [s for s in self._calendar.sessions(now - _LOOK_BACK, now) if s.closes + _SETTLE <= now]
        if not done or self._calendar.is_open(now):
            return []
        closes = done[-1].closes
        saved = []
        for account in await self._portfolio.accounts():
            values = await self._portfolio.values(account.id)
            if account.created_at > closes or (values and values[-1].at >= closes):
                continue
            try:
                saved.append(await self._portfolio.save_value(account.id, closes))
            except AppError as error:
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "account_value.not_saved",
                    account=str(account.id),
                    reason=error.message,
                )
        return saved
