"""What an account can do, and the limit on calls."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest
from broker_contract import ACME, HIGH, LOW, NOW, order

from quantdesk.brokers.capabilities import Capabilities, refuse_impossible
from quantdesk.brokers.errors import BrokerDownError, BrokerRejectedError
from quantdesk.brokers.rate_limit import BrokerCalls, Need
from quantdesk.core.clock import SimulatedClock
from quantdesk.instruments.models import Instrument, Kind

CAN = Capabilities(
    frozenset({Kind.SHARE, Kind.OPTION}), 2, can_replace=True, can_short=True, longest_client_id=35
)
ITEMS = {item.id: item for item in (ACME, LOW, HIGH)}


def ask(can: Capabilities, *legs: tuple[Instrument, int], limit: str = "1", name: str | None = None) -> None:
    one = order(*legs, limit=limit)
    refuse_impossible(can, one.intent.legs, one.intent.limit_price, ITEMS, name or one.id)


def test_what_fits() -> None:
    ask(CAN, (ACME, 1))
    ask(CAN, (LOW, 1), (HIGH, -1), limit="-0.50")  # a credit


@pytest.mark.parametrize(
    ("legs", "limit", "name", "problem"),
    [
        ([(ACME, 1)], "0", None, "above zero"),
        ([(ACME, 1)], "NaN", None, "limit price"),
        ([(ACME, 1)], "1", "q" * 36, "too long"),
        ([(ACME, 1), (LOW, 1), (HIGH, 1)], "1", None, "at most 2 legs"),
    ],
)
def test_what_does_not(
    legs: list[tuple[Instrument, int]], limit: str, name: str | None, problem: str
) -> None:
    one = order(*legs, limit="1")
    with pytest.raises(BrokerRejectedError, match=problem):
        refuse_impossible(CAN, one.intent.legs, D(limit), ITEMS, name or one.id)


def test_a_kind_that_the_account_does_not_have() -> None:
    only_shares = Capabilities(
        frozenset({Kind.SHARE}), 1, can_replace=False, can_short=False, longest_client_id=35
    )
    with pytest.raises(BrokerRejectedError, match="cannot trade: option"):
        ask(only_shares, (LOW, 1))


class Line:
    """Calls whose waiting is written down."""

    def __init__(self) -> None:
        self.clock = SimulatedClock(NOW)
        self.waited: list[float] = []
        self.calls = BrokerCalls(
            "Broker", self.clock, calls=5, period=timedelta(seconds=60), kept_free=2, sleep=self.sleep
        )

    async def sleep(self, seconds: float) -> None:
        self.waited.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))

    async def ask(self, need: Need = Need.NORMAL, *, fail: bool = False) -> str:
        async def work() -> str:
            if fail:
                raise BrokerDownError("no answer")
            return "done"

        return await self.calls.run(work, need)


async def test_room_is_kept_for_cancels_and_exits() -> None:
    line = Line()
    for _ in range(3):
        await line.ask()
    assert line.waited == []
    await line.ask(Need.URGENT)
    await line.ask(Need.URGENT)
    assert line.waited == []
    await line.ask()
    assert line.waited == [60]


async def test_urgent_calls_are_limited_too() -> None:
    line = Line()
    for _ in range(6):
        await line.ask(Need.URGENT)
    assert line.waited == [60]


async def test_after_five_failures_only_urgent_calls_are_tried() -> None:
    line = Line()
    for _ in range(5):
        with pytest.raises(BrokerDownError):
            await line.ask(fail=True)
    with pytest.raises(Exception, match="paused"):
        await line.ask()
    assert await line.ask(Need.URGENT) == "done"
    line.clock.advance(timedelta(seconds=30))
    assert await line.ask() == "done"


@pytest.mark.parametrize("kept", [0, 5])
def test_some_room_must_be_kept(kept: int) -> None:
    with pytest.raises(ValueError, match="kept free"):
        BrokerCalls("B", SimulatedClock(NOW), calls=5, period=timedelta(seconds=1), kept_free=kept)


async def test_normal_calls_wait_although_some_room_is_left() -> None:
    line = Line()
    for _ in range(4):
        await line.ask()
    assert line.waited == [60]


def test_the_broker_must_know_the_whole_order() -> None:
    parts = order((ACME, 1)).intent.legs
    half = replace(parts[0], quantity=D("0.5"))
    with pytest.raises(BrokerRejectedError, match="whole shares"):
        refuse_impossible(CAN, (half,), D(1), ITEMS, "id")
