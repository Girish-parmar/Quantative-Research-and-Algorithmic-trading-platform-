"""Live prices of Interactive Brokers, below the real library."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from datetime import UTC, datetime
from decimal import Decimal as D
from typing import Any
from uuid import UUID

import pytest
from ib_async import IB, Contract, StartupFetch
from ibkr_gateway import Gateway, Session
from ledger_samples import FUTURE
from order_samples import ACME

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Quote
from quantdesk.core.errors import BrokerError
from quantdesk.instruments.models import Instrument
from quantdesk.livedata.models import Beat, PriceEvent, Trade
from quantdesk.livedata.providers.ibkr import IbkrPrices

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
BID_SIZE, BID, ASK, ASK_SIZE, TRADE = 0, 1, 2, 3, 48


class Site:
    def __init__(self) -> None:
        self.clock = SimulatedClock(NOW)
        self.gateway = Gateway(self.clock, {}, at_market_data=self.asked)
        self.lines: dict[int, int] = {}
        self.source = IbkrPrices(self.reach, self, self, self.clock, silence=0.05)

    async def reach(self) -> IB:
        ib = self.gateway.make()
        await ib.connectAsync("x", 4002, 13, fetchFields=StartupFetch(0))
        return ib

    async def of(self, ib: IB, instrument_id: UUID) -> Contract:
        return Contract(conId=1 if instrument_id == ACME.id else 2, exchange="SMART")

    async def get(self, instrument_id: UUID) -> Instrument:
        return ACME if instrument_id == ACME.id else FUTURE

    def asked(self, session: Session, number: int, contract: Contract) -> None:
        self.lines[contract.conId] = number

    def send(self, contract: int, *ticks: tuple[int, Any, float], kind: int = 1) -> None:
        wrapper, line = self.gateway.sessions[0].wrapper, self.lines[contract]
        wrapper.tcpDataArrived()
        wrapper.marketDataType(line, kind)
        for tick, price, size in ticks:
            if tick == TRADE:
                wrapper.tickString(line, tick, price)
            else:
                wrapper.priceSizeTick(line, tick, price, size)
        wrapper.tcpDataProcessed()


@pytest.fixture
async def site() -> AsyncIterator[Site]:
    yield Site()


async def heard(site: Site, count: int, *work: Callable[[], None]) -> list[PriceEvent]:
    """What is not a beat."""
    found: list[PriceEvent] = []
    async with asyncio.timeout(3), aclosing(site.source.stream([ACME.id, FUTURE.id])) as events:
        assert isinstance(await anext(events), Beat)
        for one in work:
            one()
        async for event in events:
            if not isinstance(event, Beat):
                found.append(event)
            if len(found) >= count:
                break
    return found


async def test_quotes_and_trades(site: Site) -> None:
    trade = f"5001.25;3;{int(NOW.timestamp() * 1000)};100;5000;true"
    found = await heard(
        site,
        4,
        lambda: site.send(1, (BID, 99.99, 200), (ASK, 100.01, 300), (TRADE, trade, 0)),
        lambda: site.send(1, (BID, -1, 0)),
        lambda: site.send(2, (BID, 5001.0, 4), (ASK, 5001.25, 5), (TRADE, trade, 0)),
    )
    assert found[:2] == [
        Quote(ACME.id, D("99.99"), D("100.01"), D(200), D(300), NOW, NOW),
        Quote(ACME.id, None, D("100.01"), None, D(300), NOW, NOW),
    ]
    assert found[2] == Trade(FUTURE.id, D("5001.25"), D(3), NOW, NOW)
    assert found[3] == Quote(FUTURE.id, D("5001"), D("5001.25"), D(4), D(5), NOW, NOW)
    assert site.gateway.price_kinds == [1]  # only live prices are asked for
    assert site.gateway.sessions == []  # it closed its connection


async def test_old_prices_are_not_shown_as_live(site: Site) -> None:
    found = await heard(
        site,
        1,
        lambda: site.send(1, (BID, 90, 1), (ASK, 91, 1), kind=3),
        lambda: site.send(1, (BID, 95, 1), (ASK, 96, 1), kind=2),
        lambda: site.send(1, (BID, 99, 1), (ASK, 100, 1)),
    )
    assert [event.bid for event in found if isinstance(event, Quote)] == [D(99)]


@pytest.mark.parametrize(
    ("code", "text"), [(1100, "lost its connection"), (10197, "somewhere else"), (2103, "source of prices")]
)
async def test_what_ends_it(site: Site, code: int, text: str) -> None:
    with pytest.raises(BrokerError, match=text):
        await heard(site, 1, lambda: site.gateway.error(code, "x"))


async def test_a_missing_plan_is_only_a_warning(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    await heard(
        site, 1, lambda: site.gateway.error(354, "Not subscribed", site.lines[2]),
        lambda: site.send(1, (BID, 99, 1), (ASK, 100, 1)),
    )  # fmt: skip
    assert "prices.not_in_your_plan" in caplog.text


async def test_a_lost_connection(site: Site) -> None:
    with pytest.raises(BrokerError, match="was lost"):
        await heard(site, 1, site.gateway.restart)
    with pytest.raises(BrokerError, match="does not answer"):
        await heard(site, 1)
