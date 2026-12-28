"""Strategies in the real database: versions, restarts, loops, Python code and the web routes."""

import asyncio
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import CALENDAR, SOURCE, at, save_daily_bars
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container, build_container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.database import database_url
from quantdesk.core.domain import Mode
from quantdesk.indicators.errors import LookAheadError
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.evaluator import Evaluator
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Action, Holding, Moment, OptionQuote, Run, Step, StepKind
from quantdesk.strategies.python_api import PythonStrategy
from quantdesk.strategies.repository import SavedActions
from quantdesk.strategies.service import StrategyRunner, StrategyService

FIRST, LAST = date(2026, 1, 5), date(2026, 3, 2)
NOW = at(LAST, 18)
OWNER = uuid4()


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


class AnyEvidence:
    async def shows(self, version_id: UUID, state: State, evidence_id: UUID) -> bool:
        return True

    async def covers(self, version_id: UUID, values: Mapping[str, object]) -> bool:
        return True


def compare(left: object, op: str, right: object) -> dict[str, object]:
    return {"left": left, "op": op, "right": right}


def document(**changes: object) -> dict[str, Any]:
    price = {"price": "close"}
    loss = {"measure": "position_loss_pct"}
    halve = {"id": "halve", "mode": "once", "when": compare(loss, ">=", 0.03)}
    again = {"id": "again", "mode": "continuous", "when": compare(loss, ">=", 0.10)}
    twice = {"max_times": 2, "minutes_between": 60}
    base: dict[str, Any] = {
        "schema_version": 1, "name": "Simple", "universe": ["ACME"], "timeframe": "1d",
        "data": {"source": SOURCE, "prices": "raw"},
        "sets": [
            {
                "id": "main", "entry": compare(price, ">", 100), "exit": compare(price, "<", 50),
                "legs": [{"kind": "share", "side": "buy"}],
                "sizing": {"method": "share_of_equity", "share": 0.1},
                "adjustments": [
                    {**halve, "action": {"type": "reduce", "fraction": 0.5}},
                    {**again, "action": {"type": "reduce", "fraction": 0.5}, **twice},
                ],
            }
        ],
        "limits": {"max_entries_per_day": 1},
    }  # fmt: skip
    return base | changes


async def prices(container: Container, symbol: str = "ACME", last: float = 101) -> UUID:
    share = await add_share(container, symbol)
    days = len(CALENDAR.sessions(at(FIRST, 0), at(LAST, 23)))
    rows = [[95.0] * 4] * (days - 1) + [[last] * 4]
    await save_daily_bars(container, share, at(FIRST, 0), at(LAST, 23), rows)
    return share


def approving(container: Container) -> StrategyService:
    """The same service, with test results that say yes."""
    service = container.strategies
    yes = AnyEvidence()
    return StrategyService(
        container.database, container.clock, service.compiler, service.runner, container.indicators, yes
    )


async def on_paper(container: Container, data: dict[str, Any]) -> Run:
    service = approving(container)
    version = (await service.save(data, by=OWNER)).version
    for state in (State.TESTED, State.VALIDATED, State.PAPER):
        await service.move(version.id, state, by=OWNER, reason="test", evidence_id=uuid4())
    return Run(version.id, uuid4(), Mode.PAPER)


def held(share: UUID, entry: Action | None = None, result: str = "0") -> Holding:
    return Holding(entry.id if entry else uuid4(), "main", share, NOW - timedelta(days=1), D(result))


# ---- repair once ----


async def test_repair_once_fires_once_even_after_a_restart(container: Container, settings: Settings) -> None:
    share = await prices(container)
    run = await on_paper(container, document())
    (entry,), _ = await container.strategies.step(run, Moment(NOW))
    moment = Moment(NOW, (held(share, entry, "-0.04"),))
    (repair,), _ = await container.strategies.step(run, moment)
    assert (repair.step.kind, repair.step.adjustment_id) == (StepKind.ADJUSTMENT, "halve")
    assert await container.strategies.step(run, moment) == ((), ())
    restarted = build_container(settings, SimulatedClock(NOW + timedelta(days=3)))
    try:
        assert await restarted.strategies.step(run, moment) == ((), ())
        saved = await SavedActions(restarted.database).all(run)
        assert {action.id: action for action in saved} == {entry.id: entry, repair.id: repair}
        # another position of the same strategy has its own repair
        (other,), _ = await restarted.strategies.step(run, Moment(NOW, (held(share, None, "-0.04"),)))
        assert other.step.adjustment_id == "halve"
    finally:
        await restarted.close()


async def test_two_processes_cannot_both_repair(container: Container) -> None:
    share = await prices(container)
    run = await on_paper(container, document())
    moment = Moment(NOW, (held(share, None, "-0.04"),))
    found = await asyncio.gather(*(container.strategies.step(run, moment) for _ in range(5)))
    assert sum(len(actions) for actions, _ in found) == 1


async def test_a_continuous_repair_keeps_its_limits(container: Container) -> None:
    share = await prices(container)
    run = await on_paper(container, document())
    position = held(share, None, "-0.12")
    fired = []
    for minutes in (0, 30, 60, 90, 120, 180, 240):
        moment = NOW + timedelta(minutes=minutes)
        actions, _ = await container.strategies.step(run, Moment(moment, (position,)))
        fired += [(minutes, a.step.adjustment_id, a.step.number) for a in actions]
    assert fired == [(0, "halve", 1), (30, "again", 1), (90, "again", 2)]


# ---- stop looping ----


async def test_stop_looping_halts_repeated_entries(container: Container) -> None:
    await prices(container)
    await prices(container, "OTHR")
    run = await on_paper(container, document(universe=["ACME", "OTHR"]))
    actions, notes = await container.strategies.step(run, Moment(NOW))
    assert len(actions) == 1
    assert "enough entries today" in notes[0]
    # the position was closed again at once, and the entry rule is still true
    for minutes in range(1, 4):
        assert (await container.strategies.step(run, Moment(NOW + timedelta(minutes=minutes))))[0] == ()
    # the next day the limit is free again, but not for the same bar
    actions, _ = await container.strategies.step(run, Moment(NOW + timedelta(hours=8)))
    assert len(actions) == 1
    seen = await SavedActions(container.database).all(run)
    assert len({action.step.instrument_id for action in seen}) == 2
    assert (await container.strategies.step(run, Moment(NOW + timedelta(hours=9))))[0] == ()


async def test_many_processes_together_stay_under_the_entry_limit(container: Container) -> None:
    await prices(container)
    run = await on_paper(container, document())
    log = SavedActions(container.database)
    steps = [Step(StepKind.ENTRY, "main", uuid4(), None, bar_time=NOW) for _ in range(8)]
    found = await asyncio.gather(*(log.add(run, step, (), NOW, 3) for step in steps))
    assert sum(action is not None for action in found) == 3


async def test_an_exit_can_be_tried_again(container: Container) -> None:
    share = await prices(container, last=40)
    run = await on_paper(container, document())
    moment = Moment(NOW, (held(share),))
    numbers = [(await container.strategies.step(run, moment))[0][0].step.number for _ in range(2)]
    assert numbers == [1, 2]


# ---- versions and states ----


async def test_an_approved_version_cannot_be_edited(container: Container) -> None:
    await prices(container)
    service = approving(container)
    run = await on_paper(container, document())
    before = await service.get(run.version_id)
    changed = document(limits={"max_entries_per_day": 3})
    new = (await service.save(changed, by=OWNER)).version
    assert (new.number, new.state, new.strategy_id) == (2, State.DRAFT, before.strategy_id)
    assert await service.get(run.version_id) == before
    assert before.state is State.PAPER
    again = await service.save(changed, by=OWNER)
    assert (again.is_new, again.version) == (False, new)
    for change in (
        "UPDATE strategy_versions SET content = '{}'",
        "DELETE FROM strategy_versions",
        "UPDATE strategy_states SET state = 'live'",
        "DELETE FROM strategy_actions",
        "UPDATE strategies SET name = 'x'",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(change))


async def test_content_that_was_changed_from_outside_is_not_used(
    container: Container, settings: Settings
) -> None:
    await prices(container)
    version = (await container.strategies.save(document(), by=OWNER)).version
    owner = create_async_engine(database_url(settings.database, admin=True))
    async with owner.begin() as connection:
        change = "UPDATE strategy_versions SET content = replace(content, '100', '10')"
        await connection.execute(text(change))
    await owner.dispose()
    with pytest.raises(StrategyError, match="outside the application"):
        await container.strategies.get(version.id)


async def test_nothing_trades_before_it_was_tested_and_nothing_is_ever_live(container: Container) -> None:
    await prices(container)
    service = container.strategies
    version = (await service.save(document(), by=OWNER)).version
    run = Run(version.id, uuid4(), Mode.PAPER)
    with pytest.raises(StrategyError, match="'draft' cannot trade"):
        await service.step(run, Moment(NOW))
    with pytest.raises(StrategyError, match="No saved test result"):
        await service.move(version.id, State.TESTED, by=OWNER, reason="trust me", evidence_id=uuid4())
    yes = approving(container)
    with pytest.raises(StrategyError, match="No saved test result"):
        await yes.move(version.id, State.TESTED, by=OWNER, reason="no evidence")
    run = await on_paper(container, document(name="Other"))
    await yes.move(run.version_id, State.AWAITING_APPROVAL, by=OWNER, reason="60 days", evidence_id=uuid4())
    with pytest.raises(StrategyError, match="Live trading cannot be turned on"):
        await yes.move(run.version_id, State.LIVE, by=OWNER, reason="go", evidence_id=uuid4())
    with pytest.raises(StrategyError, match="Only paper"):
        await yes.step(replace(run, mode=Mode.LIVE), Moment(NOW))


async def test_a_paused_version_still_closes_its_positions(container: Container) -> None:
    share = await prices(container)
    run = await on_paper(container, document())
    await container.strategies.move(run.version_id, State.PAUSED, by=OWNER, reason="holiday")
    assert (await container.strategies.step(run, Moment(NOW)))[0] == ()
    (repair,), _ = await container.strategies.step(run, Moment(NOW, (held(share, None, "-0.04"),)))
    assert repair.step.kind is StepKind.ADJUSTMENT
    states = await container.strategies.states(run.version_id)
    assert [item.state for item in states] == ["draft", "tested", "validated", "paper", "paused"]


# ---- the same answer as a scan, options, events and Python ----


class Quotes:
    def __init__(self, *found: OptionQuote) -> None:
        self._found = found

    async def quotes(self, underlying_id: UUID, as_of: datetime) -> Sequence[OptionQuote]:
        return self._found


async def test_the_chosen_option_is_saved_with_its_prices(container: Container) -> None:
    await prices(container)
    data = document()
    leg = {
        "kind": "option",
        "side": "buy",
        "right": "call",
        "days_to_expiry": {"min": 20, "max": 40},
        "delta": 0.5,
    }
    data["sets"][0]["legs"] = [leg]
    run = await on_paper(container, data)
    assert (await container.strategies.step(run, Moment(NOW))) == (
        (), ("main: No call fits the rule for days and delta, with a bid and an ask.",),
    )  # fmt: skip
    best = OptionQuote(uuid4(), "call", date(2026, 4, 1), D(100), D("2.10"), D("2.20"), D("0.52"))
    log = SavedActions(container.database)
    events = type("None_", (), {"next": staticmethod(_no_event)})()
    evaluator = Evaluator(container.indicators, container.scanner.engine._measures, events)
    runner = StrategyRunner(evaluator, container.scanner.bars, Quotes(best), log)
    version = await container.strategies.get(run.version_id)
    ready = await container.strategies.compiler.compile(version.document, version.instrument_ids, {})
    (action,), _ = await runner.step(run, ready, Moment(NOW))
    (contract,) = action.contracts
    assert (contract.instrument_id, contract.bid, contract.ask) == (best.instrument_id, D("2.10"), D("2.20"))
    assert await log.all(run) == [action]


async def _no_event(*_: object) -> str:
    return "none"


async def test_events_of_the_calendar_stop_an_entry(container: Container) -> None:
    share = await prices(container)
    data = document(events=[{"type": "earnings", "action": "block_entries", "days": 3}])
    run = await on_paper(container, data)
    actions, notes = await container.strategies.step(run, Moment(NOW))
    assert (actions, "event rule for earnings" in notes[0]) == ((), True)  # the date is not known
    known = NewEvent(EventKind.EARNINGS, share, NOW + timedelta(days=10), None, NOW, "test", "Q1")
    await container.market_events.record(known, by=OWNER)
    assert len((await container.strategies.step(run, Moment(NOW)))[0]) == 1
    rates = document(name="Rates", events=[{"type": "central_bank", "action": "block_entries", "days": 3}])
    assert (await container.strategies.step(await on_paper(container, rates), Moment(NOW)))[0] == ()


CODE = """
def compute(bars, parameters):
    up = bars.close > parameters["level"]
    return {"entry": up, "exit": ~up}
"""


async def test_a_strategy_in_python_gives_the_same_steps(container: Container) -> None:
    await prices(container)
    data = document(name="Coded")
    del data["sets"][0]["entry"], data["sets"][0]["exit"]
    data["parameters"] = {"level": {"type": "int", "default": 100, "min": 50, "max": 200, "step": 1}}
    saved = await container.strategies.save_python(PythonStrategy("above", CODE, 1, data), by=OWNER)
    entry = saved.version.document.sets[0].entry
    assert entry["left"] == {"indicator": "above", "version": "1", "output": "entry", "level": "$level"}
    service = approving(container)
    for state in (State.TESTED, State.VALIDATED, State.PAPER):
        await service.move(saved.version.id, state, by=OWNER, reason="test", evidence_id=uuid4())
    run = Run(saved.version.id, uuid4(), Mode.PAPER)
    assert (await service.step(run, Moment(NOW), {"level": 102}))[0] == ()
    assert len((await service.step(run, Moment(NOW), {"level": 100}))[0]) == 1
    ahead = """
def compute(bars, parameters):
    up = bars.close >= bars.close.max()
    return {"entry": up, "exit": ~up}
"""
    data["name"] = "Ahead"
    with pytest.raises((LookAheadError, StrategyError)):
        await container.strategies.save_python(PythonStrategy("ahead", ahead, 1, deepcopy(data)), by=OWNER)
    assert "Ahead" not in {item.document.name for item in await container.strategies.newest()}


async def test_the_routes_save_reopen_and_refuse(container: Container) -> None:
    await prices(container)
    trader = (await container.access.invite("Tess", Role.TRADER)).user_id
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, trader))
        base = "/api/v1/strategies"
        assert (await client.post(f"{base}/check", json=document())).json() == {"ok": True}
        assert (await client.get(base)).json() == []
        made = (await client.post(base, json=document())).json()
        assert (made["state"], made["number"]) == ("draft", 1)
        again = (await client.get(f"{base}/versions/{made['id']}")).json()
        assert again == made
        assert (await client.post(base, json=again["document"])).json() == made
        assert (await client.get(base)).json() == [made]
        assert (await client.get(f"{base}/{made['strategy_id']}/versions")).json() == [made]
        bad = await client.post(base, json=document(universe=["NOPE"]))
        assert (bad.status_code, bad.json()["message"]) == (422, "universe: NOPE is not known.")
        states = f"{base}/versions/{made['id']}/states"
        for state in ("live", "paper", "tested"):
            reply = await client.post(states, json={"state": state, "reason": "please"})
            assert reply.status_code == 409, state
        assert (await client.post(states, json={"state": "retired", "reason": "old"})).status_code == 200
        assert [item["state"] for item in (await client.get(states)).json()] == ["draft", "retired"]
        assert (await client.get(f"{base}/versions/{uuid4()}")).status_code == 404


async def test_the_route_names_what_a_condition_can_measure(container: Container) -> None:
    trader = (await container.access.invite("Tess", Role.TRADER)).user_id
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, trader))
        found = (await client.get("/api/v1/strategies/measures")).json()
    assert {"model", "implied_volatility", "rotation"} <= set(found["general"])
    assert found["position"] == ["days_held", "days_to_expiry", "position_loss_pct", "position_profit_pct"]
    assert found["strategy"] == ["strategy_loss_pct", "strategy_profit_pct"]
    assert not set(found["general"]) & {*found["position"], *found["strategy"]}
