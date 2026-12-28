"""Reports from the real ledger, and the value of the account after each trading day."""

import logging
from collections.abc import AsyncGenerator
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import at

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.scheduler import scheduler_jobs
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Bar, Fill, Mode, Quote, Side, Timeframe
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.repository import LiveRepository
from quantdesk.portfolio.models import Details

MONDAY = date(2026, 3, 2)
OPEN = at(MONDAY, 9, 30)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(OPEN)


@pytest.fixture
async def account(container: Container) -> UUID:
    found = await container.portfolio.open_account("Paper", Mode.PAPER, by=uuid4())
    await container.portfolio.deposit(found.id, D(10_000), Details(OPEN, "start", "t"))
    return found.id


async def buy(container: Container, account: UUID, share: UUID, quantity: int, price: str) -> None:
    now = container.clock.now()
    side = Side.BUY if quantity > 0 else Side.SELL
    fill = Fill(uuid4().hex, "o", share, side, D(abs(quantity)), D(price), D(1), now)
    await container.portfolio.record_fill(account, fill, Details(now, "", "t"))


class Prices:
    """One trade in each minute."""

    name = "given"

    def __init__(self, share: UUID, clock: SimulatedClock, *prices: str) -> None:
        self._share, self._clock, self._prices = share, clock, prices

    async def stream(self, _: object) -> AsyncGenerator[PriceEvent]:
        yield Beat()
        for price in self._prices:
            now = self._clock.now()
            yield Quote(self._share, D(price), D(price), D(9), D(9), now, now)
            yield Trade(self._share, D(price), D(1), now, now)
            self._clock.advance(MINUTE)
            yield Beat()
        self._clock.advance(MINUTE)
        yield Beat()


async def test_a_trade_with_its_best_and_worst_moment(
    container: Container, account: UUID, clock: SimulatedClock
) -> None:
    share = await add_share(container)
    await buy(container, account, share, 100, "10")
    bars = []
    for price in ("10", "9", "12", "11"):
        start, p = clock.now(), D(price)
        clock.advance(MINUTE)
        bars.append((Timeframe.M1, Bar(share, start, clock.now(), clock.now(), p, p, p, p, D(1))))
    async with container.database.transaction() as session:
        await LiveRepository(session).add_bars(bars)
    await buy(container, account, share, -100, "11")
    (found,) = await container.performance.closed_trades(account)
    assert found.trade.result == 98
    assert found.excursion is not None
    assert (found.excursion.best, found.excursion.worst) == (D(199), D(-101))
    assert await container.performance.closed_trades(account) == [found]  # now from the saved line
    report = await container.performance.report(account)
    assert (report.trades.trades, report.trades.evidence.strength) == (1, "weak")
    assert report.split.total == 98
    other = await container.performance.report(account, strategy_version_id=uuid4())
    assert other.trades.trades == 0


async def test_the_account_is_valued_once_after_each_trading_day(
    container: Container, account: UUID, clock: SimulatedClock, caplog: pytest.LogCaptureFixture
) -> None:
    performance, book = container.performance, container.portfolio
    share = await add_share(container)
    await container.livedata.watch(share)
    await buy(container, account, share, 100, "10")
    assert await performance.close_day() == []  # the market is open
    clock.move_to(at(MONDAY, 16, 14))
    assert await performance.close_day() == []
    clock.move_to(at(MONDAY, 16, 15))
    with caplog.at_level(logging.WARNING):
        assert await performance.close_day() == []
    assert "account_value.not_saved" in caplog.text  # there is no price yet
    await container.livedata.run_once(Prices(share, clock, "12"))
    (saved,) = await performance.close_day()
    assert (saved.at, saved.equity) == (at(MONDAY, 16), D(10_199))
    assert await performance.close_day() == []
    for moment, expected in (
        (at(date(2026, 3, 3), 11), 0),  # open
        (at(date(2026, 3, 4), 1), 1),  # the night after Tuesday
        (at(date(2026, 3, 5), 11), 0),  # open again, so the value of Wednesday was missed
        (at(date(2026, 3, 6), 20), 1),  # Friday; nothing is invented for the days before
        (at(date(2026, 3, 8), 12), 0),  # Sunday
    ):
        clock.move_to(moment)
        assert len(await performance.close_day()) == expected, moment
    days = [item.at.date() for item in await book.values(account)]
    assert days == [MONDAY, date(2026, 3, 3), date(2026, 3, 6)]
    young = await book.open_account("Young", Mode.PAPER, by=uuid4())
    assert await performance.close_day() == []
    assert await book.values(young.id) == []
    report = await performance.report(account)
    assert (report.metrics.days, report.metrics.total_return) == (2, 0)


async def test_the_scheduler_saves_the_values(container: Container) -> None:
    assert "account values" in {job.name for job in scheduler_jobs(container)}


async def test_the_routes(container: Container, account: UUID, clock: SimulatedClock) -> None:
    share = await add_share(container)
    await buy(container, account, share, 10, "10")
    clock.advance(MINUTE)
    await buy(container, account, share, -10, "12")
    person = (await container.access.invite("Vera", Role.VIEWER)).user_id
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, person))
        base = f"/api/v1/performance/{account}"
        report = (await client.get(base, params={"risk_free": 0.04})).json()
        assert report["trades"]["evidence"]["strength"] == "weak"
        assert "Only 1 closed trades" in report["trades"]["evidence"]["reasons"][0]
        assert (report["metrics"]["sharpe"], report["metrics"]["risk_free"]) == (None, 0.04)
        assert D(report["split"]["total"]) == D(report["split"]["parts"][0]["total"]) == 18
        (trade,) = (await client.get(f"{base}/trades")).json()
        assert (D(trade["result"]), trade["best"], trade["prices"]) == (D(18), None, 0)
        assert datetime.fromisoformat(trade["closed_at"]) == clock.now()
        assert (await client.get(f"/api/v1/performance/{uuid4()}")).status_code == 404
        assert (await client.get(base, params={"risk_free": 2})).status_code == 422


async def test_the_days_of_an_account_have_holes(
    container: Container, account: UUID, clock: SimulatedClock
) -> None:
    first = container.calendar.sessions(OPEN, OPEN + timedelta(days=9))
    for number in (0, 1, 3):
        clock.move_to(first[number].closes + MINUTE)
        await container.portfolio.save_value(account, first[number].closes)
    found = await container.performance.days(account)
    assert [day for day, _ in found] == [session.day for session in first[:4]]
    assert [value and value.equity for _, value in found] == [10_000, 10_000, None, 10_000]
    other = await container.portfolio.open_account("New", Mode.PAPER, by=uuid4())
    assert await container.performance.days(other.id) == []
    person = (await container.access.invite("Vera", Role.VIEWER)).user_id
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, person))
        rows = (await client.get(f"/api/v1/performance/{account}/days")).json()
        assert rows[2] == {"day": str(first[2].day), "at": None, "equity": None, "deposits": None}
        assert (D(rows[3]["equity"]), D(rows[3]["deposits"])) == (D(10_000), D(10_000))
        assert (await client.get(f"/api/v1/performance/{uuid4()}/days")).status_code == 404
