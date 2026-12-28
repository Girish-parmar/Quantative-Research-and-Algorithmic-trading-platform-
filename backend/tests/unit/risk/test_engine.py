"""The whole gate: the smallest size wins, a failing rule refuses, and exits stay possible."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from risk_samples import (
    ACCOUNT,
    BUY,
    NOW,
    SELL,
    engine,
    facts,
    leg,
    limits,
    option,
    order,
    share,
    snapshot,
    working,
)

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Mode, OrderIntent
from quantdesk.instruments.models import Right
from quantdesk.market_events.models import EventKind, MarketEvent
from quantdesk.risk.errors import RiskRefusedError
from quantdesk.risk.models import Decision, Outcome, RiskSnapshot, RuleResult, WorkingOrder, scaled
from quantdesk.risk.service import RiskEngine, RiskService

ACME, OTHER = share(), share("OTHR")
CALL_50, CALL_60 = option(Right.CALL, 50, ACME), option(Right.CALL, 60, ACME)
KNOWN = (
    facts(ACME, "50"),
    facts(OTHER, "20"),
    facts(CALL_50, "2", delta=D("0.5"), gamma=D("0.05")),
    facts(CALL_60, "0.50", delta=D("0.1"), gamma=D("0.02")),
)
ENGINE = engine()
LOST = {"equity": D(80_000), "blocked": ("Trading is paused.",), "cash": D(0), "orders_last_minute": 99}
"""Every limit for new risk is passed."""


def world(**changes: Any) -> RiskSnapshot:
    return snapshot(*KNOWN, **changes)


def close(quantity: int, **changes: Any) -> OrderIntent:
    return order(leg(ACME, SELL, quantity, opens=False), **changes)


class Fixed:
    """A rule with a prepared answer."""

    name = "fixed"

    def __init__(self, units: int | Exception) -> None:
        self._units = units

    def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult:
        if isinstance(self._units, Exception):
            raise self._units
        return RuleResult(self.name, Outcome.ALLOW, self._units)


def with_rules(*rules: Fixed) -> RiskEngine:
    return RiskEngine(*limits(), new_risk=rules)


def test_the_smallest_size_wins_and_every_rule_is_shown() -> None:
    units, reduces, results = ENGINE.judge(order(leg(ACME, BUY, 100)), world(cash=D(750)))
    assert (units, reduces) == (15, False)
    assert len(results) == 22
    shrunk = {item.rule: item.units for item in results if item.outcome is Outcome.SHRINK}
    assert shrunk == {"loss_per_trade": 20, "cash": 15}


@pytest.mark.parametrize("units", [-1, 101, RuntimeError("broken"), ZeroDivisionError()])
def test_a_rule_that_fails_or_asks_for_more_refuses_the_order(
    units: int | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    found, _, results = with_rules(Fixed(100), Fixed(units)).judge(order(leg(ACME, BUY, 100)), world())
    assert found == 0
    assert results[-1].outcome is Outcome.REFUSE
    assert "RISK_RULE_FAILED" in caplog.text


def test_a_smaller_size_must_pass_every_rule_again() -> None:
    class OnlyWhole(Fixed):
        """Like a hedge that protects only in its full size."""

        def check(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RuleResult:
            whole = intent.legs[0].quantity == 100
            return RuleResult(self.name, Outcome.ALLOW if whole else Outcome.REFUSE, 100 if whole else 0)

    assert with_rules(OnlyWhole(0)).judge(order(leg(ACME, BUY, 100)), world())[0] == 100
    assert with_rules(OnlyWhole(0), Fixed(60)).judge(order(leg(ACME, BUY, 100)), world())[0] == 0


def test_a_fraction_of_a_share_is_refused() -> None:
    intent = order(replace(leg(ACME, BUY, 1), quantity=D("0.5")))
    assert ENGINE.judge(intent, world())[0] == 0


# ---- orders that only reduce risk ----


def test_an_exit_is_allowed_when_every_limit_is_passed() -> None:
    state = world(**LOST, positions={ACME.id: D(5_000)}, restrictions=None)
    units, reduces, results = ENGINE.judge(close(5_000), state)
    assert (units, reduces, len(results)) == (5_000, True, 4)
    assert ENGINE.judge(order(leg(ACME, BUY, 1)), state)[0] == 0


@pytest.mark.parametrize(
    ("changes", "facts_changes"),
    [
        ({"limit": None}, {}),
        ({"limit": "10"}, {}),
        ({"mode": Mode.LIVE}, {}),
        ({}, {"bid": None}),
        ({}, {"known_at": NOW - timedelta(minutes=1)}),
    ],
)
def test_an_exit_still_needs_a_valid_price(changes: dict[str, Any], facts_changes: dict[str, Any]) -> None:
    state = snapshot(facts(ACME, "50", **facts_changes), positions={ACME.id: D(100)})
    assert ENGINE.judge(close(100, **changes), state)[0] == 0


def test_an_exit_never_goes_through_zero() -> None:
    held = {ACME.id: D(100)}
    assert ENGINE.judge(close(150), world(positions=held))[:2] == (100, True)
    going = (working(leg(ACME, SELL, 100, opens=False)),)
    assert ENGINE.judge(close(1), world(positions=held, working=going))[0] == 0
    covering = order(leg(ACME, BUY, 150, opens=False))
    assert ENGINE.judge(covering, world(**LOST, positions={ACME.id: D(-100)}))[:2] == (100, True)


def test_selling_what_covers_a_sold_option_is_not_an_exit() -> None:
    held = {ACME.id: D(100), CALL_50.id: D(-1)}
    units, reduces, results = ENGINE.judge(close(100), world(positions=held))
    assert (units, reduces) == (0, False)
    assert "undefined_risk" in {item.rule for item in results if item.outcome is Outcome.REFUSE}
    spread = {CALL_60.id: D(1), CALL_50.id: D(-1)}
    only_long = order(leg(CALL_60, SELL, 1, opens=False), limit="0.5")
    assert ENGINE.judge(only_long, world(positions=spread))[:2] == (0, False)
    only_short = order(leg(CALL_50, BUY, 1, opens=False), limit="2")
    assert ENGINE.judge(only_short, world(**LOST, positions=spread))[:2] == (1, True)


def test_a_spread_is_closed_as_one_order() -> None:
    held = {CALL_60.id: D(2), CALL_50.id: D(-2)}
    both = order(leg(CALL_50, BUY, 2, opens=False), leg(CALL_60, SELL, 2, opens=False), limit="1.50")
    assert ENGINE.judge(both, world(**LOST, positions=held))[:2] == (2, True)
    # with more long than short closed, one sold call would stay uncovered
    uneven = order(leg(CALL_50, BUY, 1, opens=False), leg(CALL_60, SELL, 2, opens=False), limit="1")
    assert ENGINE.judge(uneven, world(positions=held))[:2] == (0, False)


def test_moving_a_position_is_new_risk() -> None:
    roll = order(leg(CALL_50, BUY, 1, opens=False), leg(CALL_60, SELL, 1), limit="1.50")
    held = {CALL_50.id: D(-1), ACME.id: D(100)}
    assert ENGINE.judge(roll, world(positions=held))[1] is False


# ---- many random accounts ----

SIZE = st.integers(1, 3_000)


@settings(max_examples=300)
@given(
    SIZE, st.sampled_from([BUY, SELL]), st.integers(-2_000, 2_000), st.integers(-2_000, 2_000), SIZE,
    st.integers(1_000, 200_000), st.integers(0, 200_000), st.integers(1, 500),
)  # fmt: skip
def test_no_approved_entry_breaks_a_limit(
    size: int, side: Any, held: int, other: int, waiting: int, equity: int, cash: int, stop: int
) -> None:
    money = {"equity": D(equity), "day_start_equity": D(equity), "peak_equity": D(equity), "cash": D(cash)}
    state = world(
        **money,
        positions={ACME.id: D(held), OTHER.id: D(other)},
        working=(working(leg(OTHER, BUY, waiting), limit="20"),),
        planned_loss=D(stop) / 10,
    )
    units, _, _ = ENGINE.judge(order(leg(ACME, side, size)), state)
    assert 0 <= units <= size
    if not units:
        return
    position = abs(held + (units if side is BUY else -units))
    full = abs(held) + units
    assert position == full
    others = max(abs(other), abs(other + waiting)) * 20
    assert units * 50 <= D("0.05") * equity
    assert full * 50 <= D("0.10") * equity
    assert full * 50 + others <= equity
    assert full * 5 + D(others) / 10 <= D("0.05") * equity
    assert units * D(stop) / 10 <= D("0.01") * equity
    assert units * 50 + waiting * 20 <= cash


# ---- the service ----


class Memory:
    """Keeps decisions as the database does."""

    def __init__(self) -> None:
        self.saved: list[Decision] = []

    @asynccontextmanager
    async def turn(self, account_id: UUID) -> AsyncIterator["Memory"]:
        yield self

    async def approvals(self, now: datetime) -> list[WorkingOrder]:
        return [
            WorkingOrder(
                d.intent.intent_id,
                d.intent.strategy_version_id,
                scaled(d.intent, d.units).legs,
                D(50),
                sent=False,
            )
            for d in self.saved
            if d.units and d.expires_at > now
        ]

    async def save(self, decision: Decision) -> None:
        self.saved.append(decision)

    async def get(self, decision_id: UUID) -> Decision | None:
        return next((item for item in self.saved if item.id == decision_id), None)

    async def newest(self, account_id: UUID | None, limit: int) -> list[Decision]:
        return self.saved[-limit:]


class Reader:
    def __init__(self, state: RiskSnapshot | Exception) -> None:
        self._state = state

    async def read(self, intent: OrderIntent, as_of: datetime) -> RiskSnapshot:
        if isinstance(self._state, Exception):
            raise self._state
        return self._state


class Halts:
    def __init__(self, *halted: UUID) -> None:
        self._halted = halted

    async def restrictions(self, instrument_id: UUID, *, as_of: datetime) -> list[MarketEvent]:
        if instrument_id not in self._halted:
            return []
        return [_halt(instrument_id)]


def _halt(instrument_id: UUID) -> MarketEvent:
    return MarketEvent(
        EventKind.HALT, instrument_id, NOW, None, NOW, "test", "Halt",
        key=uuid4(), version=1, cancelled=False, recorded_at=NOW,
    )  # fmt: skip


def service(*halted: UUID) -> tuple[RiskService, Memory, SimulatedClock]:
    book, clock = Memory(), SimulatedClock(NOW)
    return RiskService(ENGINE, book, Halts(*halted), clock), book, clock


async def test_an_approved_order_is_accepted_only_as_it_was_approved() -> None:
    risk, book, clock = service()
    decision, approved = await risk.decide(order(leg(ACME, BUY, 100)), Reader(world()))
    assert approved is not None
    assert (decision.outcome, approved.units, approved.intent.legs[0].quantity) == (Outcome.SHRINK, 20, D(20))
    assert book.saved == [decision]
    await risk.confirm(approved)
    more = replace(approved.intent, legs=(leg(ACME, BUY, 100),))
    changed: Sequence[Any] = (
        replace(approved, intent=more),
        replace(approved, units=100),
        replace(approved, intent=replace(approved.intent, limit_price=D(51))),
        replace(approved, expires_at=NOW + timedelta(days=1)),
        replace(approved, seal=b""),
        replace(approved, decision_id=uuid4()),
    )
    for item in changed:
        with pytest.raises(RiskRefusedError, match="not approved"):
            await risk.confirm(item)
    with pytest.raises(RiskRefusedError, match="not approved"):
        await service()[0].confirm(approved)  # another process has another key
    clock.advance(timedelta(seconds=5))
    with pytest.raises(RiskRefusedError, match="too old"):
        await risk.confirm(approved)


async def test_an_approval_without_its_saved_decision_is_refused() -> None:
    risk, book, _ = service()
    _, approved = await risk.decide(order(leg(ACME, BUY, 1)), Reader(world()))
    book.saved.clear()
    assert approved is not None
    with pytest.raises(RiskRefusedError, match="saved risk decision"):
        await risk.confirm(approved)


async def test_an_approved_order_that_is_not_sent_yet_already_uses_its_cash() -> None:
    risk, _, clock = service()
    state = Reader(world(cash=D(1_000)))
    assert (await risk.decide(order(leg(ACME, BUY, 12)), state))[0].units == 12
    second = order(leg(ACME, BUY, 12), strategy_version_id=uuid4())
    assert (await risk.decide(second, state))[0].units == 8
    clock.advance(timedelta(seconds=6))
    state = Reader(world(cash=D(1_000), as_of=NOW, facts={ACME.id: facts(ACME, "50", known_at=clock.now())}))
    assert (await risk.decide(second, state))[0].units == 12


async def test_the_same_order_judged_again_does_not_count_twice() -> None:
    risk, _, _ = service()
    intent, state = order(leg(ACME, BUY, 20)), Reader(world(cash=D(1_000)))
    assert (await risk.decide(intent, state))[0].units == 20
    assert (await risk.decide(intent, state))[0].units == 20


async def test_a_halt_and_a_missing_snapshot_refuse_and_are_saved() -> None:
    risk, book, _ = service(ACME.id)
    decision, approved = await risk.decide(order(leg(ACME, BUY, 1)), Reader(world()))
    assert (decision.outcome, approved) == (Outcome.REFUSE, None)
    assert [item.reason for item in decision.results if item.reason] == ["Trading is halted."]
    decision, approved = await risk.decide(order(leg(OTHER, BUY, 1)), Reader(OSError("no connection")))
    assert (decision.outcome, approved, decision.results[0].rule) == (Outcome.REFUSE, None, "snapshot")
    assert len(book.saved) == 2


def test_the_sample_account_is_the_one_in_the_orders() -> None:
    assert world().account_id == order(leg(ACME, BUY, 1)).account_id == ACCOUNT
