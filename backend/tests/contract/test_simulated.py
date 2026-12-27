"""The simulated broker, with its books in memory and in a file."""

from collections.abc import AsyncIterator
from decimal import Decimal as D
from pathlib import Path

import pytest
from broker_contract import ACCOUNT, NOW, Bench, BrokerContract, Names

from quantdesk.brokers.adapters.simulated import InFile, InMemory, SimulatedBroker, Storage
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Quote
from quantdesk.instruments.models import Instrument


class SimulatedBench(Bench):
    def __init__(self, storage: Storage) -> None:
        self.clock = SimulatedClock(NOW)
        self.broker: SimulatedBroker = SimulatedBroker(ACCOUNT, self.clock, Names(), storage)

    async def quote(self, item: Instrument, bid: str, ask: str, size: int = 1_000) -> None:
        now = self.clock.now()
        await self.broker.on_quote(Quote(item.id, D(bid), D(ask), D(size), D(size), now, now))

    async def lose_next_reply(self) -> None:
        self.broker.faults.lose_reply = True

    async def reject_next(self, reason: str) -> None:
        self.broker.faults.refuse = reason

    async def go_down(self) -> None:
        self.broker.faults.down = True

    async def come_back(self) -> None:
        self.broker.faults.down = False


class TestSimulated(BrokerContract):
    @pytest.fixture(params=["memory", "file"])
    async def bench(self, request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Bench]:
        if request.param == "memory":
            yield SimulatedBench(InMemory(D(100_000)))
            return
        storage = InFile(tmp_path / "account.json")
        storage.create(D(100_000))
        yield SimulatedBench(storage)
