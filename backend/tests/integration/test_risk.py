"""Risk decisions in the real database: one at a time, saved for good, and visible."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from risk_samples import ACCOUNT, BUY, facts, leg, order, snapshot
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import OrderIntent
from quantdesk.instruments.models import Instrument
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.risk.errors import RiskRefusedError
from quantdesk.risk.models import Outcome, RiskSnapshot


class Reader:
    """An account with 1,000 in cash. It waits a little, as a real one does."""

    def __init__(self, item: Instrument) -> None:
        self._item = item

    async def read(self, intent: OrderIntent, as_of: datetime) -> RiskSnapshot:
        await asyncio.sleep(0.05)
        return snapshot(facts(self._item, "50", known_at=as_of), cash=D(1_000))


async def item_in(container: Container) -> Instrument:
    return await container.instruments.get(await add_share(container), container.clock.now())


async def test_two_strategies_cannot_spend_the_same_cash(container: Container) -> None:
    item = await item_in(container)
    orders = [order(leg(item, BUY, 12), strategy_version_id=uuid4(), account_id=ACCOUNT) for _ in range(5)]
    found = await asyncio.gather(*(container.risk.decide(intent, Reader(item)) for intent in orders))
    units = [decision.units for decision, _ in found]
    assert sorted(units) == [0, 0, 0, 8, 12]
    assert [approved is not None for _, approved in found] == [size > 0 for size in units]


async def test_a_decision_is_saved_as_it_was_and_cannot_be_changed(
    container: Container, clock: SimulatedClock
) -> None:
    item = await item_in(container)
    decision, approved = await container.risk.decide(order(leg(item, BUY, 100)), Reader(item))
    assert decision.outcome is Outcome.SHRINK
    assert await container.risk.newest(ACCOUNT) == [decision]
    assert await container.risk.newest(uuid4()) == []
    assert approved is not None
    await container.risk.confirm(approved)
    clock.advance(timedelta(seconds=5))
    with pytest.raises(RiskRefusedError):
        await container.risk.confirm(approved)
    for change in ("UPDATE risk_decisions SET units = 100", "DELETE FROM risk_decisions"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(change))


async def test_a_known_halt_refuses_an_entry(container: Container) -> None:
    item, now = await item_in(container), container.clock.now()
    await container.market_events.record(
        NewEvent(EventKind.HALT, item.id, now, None, now, "test", "Halt"), by=uuid4()
    )
    decision, _ = await container.risk.decide(order(leg(item, BUY, 1)), Reader(item))
    assert [r.reason for r in decision.results if r.reason] == ["Trading is halted."]


async def test_limits_and_refusals_are_visible(container: Container) -> None:
    item = await item_in(container)
    await container.risk.decide(replace(order(leg(item, BUY, 1)), limit_price=None), Reader(item))
    viewer = await container.access.invite("Vera", Role.VIEWER)
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, viewer.user_id))
        limits = (await client.get("/api/v1/risk/limits")).json()
        (seen,) = (await client.get("/api/v1/risk/decisions")).json()
        assert (await client.get("/api/v1/risk/decisions?limit=0")).status_code == 422
    assert limits["limits"]["live"]["enabled"] is False
    assert limits["order"]["max_order_value"] == "0.05"
    assert (seen["outcome"], seen["units"], seen["purpose"]) == ("refuse", 0, "entry")
    assert "Market orders are not allowed" in str(seen["rules"])
