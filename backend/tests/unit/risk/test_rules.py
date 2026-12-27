"""Each rule: what it allows, makes smaller and refuses. All numbers are worked out by hand."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

import pytest
from risk_samples import (
    BUY,
    NOW,
    SELL,
    STRATEGY,
    facts,
    future,
    leg,
    limits,
    option,
    order,
    share,
    snapshot,
    working,
)

from quantdesk.core.domain import Leg, Mode, OrderIntent
from quantdesk.instruments.models import Right
from quantdesk.market_events.models import EventKind
from quantdesk.risk.errors import UnknownValueError
from quantdesk.risk.models import Outcome, RiskSnapshot
from quantdesk.risk.ports import RiskRule
from quantdesk.risk.rules.portfolio_rules import usage
from quantdesk.risk.service import always, for_new_risk

ALLOW, SHRINK, REFUSE = Outcome.ALLOW, Outcome.SHRINK, Outcome.REFUSE
ACME, OTHER, ES = share(), share("OTHR"), future()
CALL_50, CALL_60 = option(Right.CALL, 50, ACME), option(Right.CALL, 60, ACME)
PUT_50, PUT_40 = option(Right.PUT, 50, ACME), option(Right.PUT, 40, ACME)
EARLY_CALL = option(Right.CALL, 60, ACME, date(2026, 3, 20))
BUY_100 = order(leg(ACME, BUY, 100))
YES_OR_NO = {
    "mode", "duplicate", "price", "blocked", "eligibility", "restrictions", "fresh_prices", "option_spread",
    "daily_loss", "drawdown", "orders_per_minute", "entries_per_day",
}  # fmt: skip


def rule(name: str, **changes: Any) -> RiskRule:
    rules = {item.name: item for item in (*always(*limits(**changes)), *for_new_risk(*limits(**changes)))}
    return rules[name]


def world(**changes: Any) -> RiskSnapshot:
    """The share is at 50, and each option has its price, delta and gamma."""
    known = (
        facts(ACME, "50"), facts(OTHER, "20"), facts(ES, "1000", margin=D(5_000)),
        facts(CALL_50, "2", delta=D("0.5"), gamma=D("0.05")), facts(CALL_60, "0.50", delta=D("0.1"), gamma=D("0.02")),
        facts(PUT_50, "2", delta=D("-0.5"), gamma=D("0.05")), facts(PUT_40, "0.50", delta=D("-0.1"), gamma=D("0.02")),
        facts(EARLY_CALL, "0.10", delta=D("0.05"), gamma=D("0.02")),
    )  # fmt: skip
    return snapshot(*known, **changes)


def with_facts(item: Any, **changes: Any) -> RiskSnapshot:
    found = world()
    return replace(found, facts={**found.facts, item.id: replace(found.facts[item.id], **changes)})


def check(name: str, intent: OrderIntent, state: RiskSnapshot, **changes: Any) -> tuple[Outcome, int]:
    found = rule(name, **changes).check(intent, state)
    assert found.rule == name
    assert bool(found.reason) == (found.outcome is not ALLOW)
    return found.outcome, found.units


def shares(quantity: int, **changes: Any) -> OrderIntent:
    return order(leg(ACME, BUY, quantity), **changes)


def close(quantity: int, **changes: Any) -> OrderIntent:
    return order(leg(ACME, SELL, quantity, opens=False), **changes)


# ---- rules that answer with a size: allow, shrink and refuse ----

# ruff: noqa: E501 - one case on one line is easier to compare
SIZES: list[tuple[str, OrderIntent, dict[str, Any], tuple[Outcome, int]]] = [
    # one order is at most 5% of 100,000: 5,000
    ("order_value", shares(100), {}, (ALLOW, 100)),
    ("order_value", shares(101), {}, (SHRINK, 100)),
    ("order_value", shares(100, limit="50.50"), {}, (SHRINK, 99)),
    ("order_value", shares(100, limit="49.50"), {}, (ALLOW, 100)),
    ("order_value", shares(1), {"equity": D(999)}, (REFUSE, 0)),
    # one trade loses at most 1%: 1,000. Without a stop the whole price can be lost.
    ("loss_per_trade", shares(20), {}, (ALLOW, 20)),
    ("loss_per_trade", shares(100), {}, (SHRINK, 20)),
    ("loss_per_trade", shares(1), {"equity": D(4_999)}, (REFUSE, 0)),
    ("loss_per_trade", shares(300), {"planned_loss": D(5)}, (SHRINK, 200)),
    ("loss_per_trade", order(leg(ACME, SELL, 10)), {}, (REFUSE, 0)),
    ("loss_per_trade", order(leg(ACME, SELL, 300)), {"planned_loss": D(5)}, (SHRINK, 200)),
    # a 50/60 call spread for 1.50 loses at most 150
    ("loss_per_trade", order(leg(CALL_50, BUY, 7), leg(CALL_60, SELL, 7), limit="1.50"), {}, (SHRINK, 6)),
    # sold for 1.50 it loses at most 850
    ("loss_per_trade", order(leg(CALL_50, SELL, 2), leg(CALL_60, BUY, 2), limit="-1.50"), {}, (SHRINK, 1)),
    ("loss_per_trade", order(leg(CALL_50, SELL, 1), limit="2"), {}, (REFUSE, 0)),
    ("loss_per_trade", order(leg(CALL_50, SELL, 2), limit="2"), {"positions": {ACME.id: D(100)}}, (SHRINK, 1)),
    ("loss_per_trade", order(leg(PUT_50, SELL, 1), limit="2"), {}, (REFUSE, 0)),  # 5,000 less the 200
    # a planned loss never counts for options
    ("loss_per_trade", order(leg(PUT_50, SELL, 1), limit="2"), {"planned_loss": D(1)}, (REFUSE, 0)),
    # 1% of the daily volume, together with orders that are still working
    ("daily_volume", shares(100), {"volume": 10_000}, (ALLOW, 100)),
    ("daily_volume", shares(100), {"volume": 9_999}, (SHRINK, 99)),
    ("daily_volume", shares(100), {"volume": 10_000, "working": (working(leg(ACME, BUY, 30)),)}, (SHRINK, 70)),
    ("daily_volume", shares(100), {"volume": 99}, (REFUSE, 0)),
    ("daily_volume", shares(100), {"volume": 0}, (REFUSE, 0)),
    ("cash", shares(100), {"cash": D(5_000)}, (ALLOW, 100)),
    ("cash", shares(100), {"cash": D(5_000), "fees_per_unit": D("0.01")}, (SHRINK, 99)),
    ("cash", shares(100), {"cash": D(5_000), "working": (working(leg(OTHER, BUY, 100), limit="20"),)}, (SHRINK, 60)),
    ("cash", shares(100), {"cash": D(0)}, (REFUSE, 0)),
    ("cash", order(leg(ACME, SELL, 100)), {"cash": D(1_000)}, (SHRINK, 20)),
    ("cash", order(leg(CALL_50, SELL, 2), leg(CALL_60, BUY, 2), limit="-1.50"), {"cash": D(900)}, (SHRINK, 1)),
    ("cash", order(leg(CALL_50, SELL, 1), limit="2"), {"cash": D(0), "positions": {ACME.id: D(100)}}, (ALLOW, 1)),
    ("cash", order(leg(ES, BUY, 3), limit="1000"), {"cash": D(10_000)}, (SHRINK, 2)),
    # a sale that is still working gives no cash yet
    (
        "cash", shares(100),
        {"cash": D(0), "positions": {OTHER.id: D(500)}, "working": (working(leg(OTHER, SELL, 500, opens=False)),)},
        (REFUSE, 0),
    ),
    # one instrument is at most 10%: 10,000
    ("position_limit", shares(200), {}, (ALLOW, 200)),
    ("position_limit", shares(200), {"positions": {ACME.id: D(150)}}, (SHRINK, 50)),
    ("position_limit", shares(200), {"positions": {ACME.id: D(200)}}, (REFUSE, 0)),
    ("position_limit", shares(200), {"working": (working(leg(ACME, BUY, 60)),)}, (SHRINK, 140)),
    ("position_limit", order(leg(ACME, SELL, 300)), {}, (SHRINK, 200)),
    # an exit that has not filled yet makes no room
    (
        "position_limit", shares(100),
        {"positions": {ACME.id: D(200)}, "working": (working(leg(ACME, SELL, 200, opens=False)),)}, (REFUSE, 0),
    ),
    # a call with a delta of 0.5 counts as 50 shares: 2,500
    ("position_limit", order(leg(CALL_50, BUY, 5), limit="2"), {}, (SHRINK, 4)),
    # everything together is at most 100%
    ("total_exposure", shares(100), {"positions": {OTHER.id: D(4_750)}}, (ALLOW, 100)),
    ("total_exposure", shares(100), {"positions": {OTHER.id: D(4_800)}}, (SHRINK, 80)),
    ("total_exposure", shares(100), {"positions": {OTHER.id: D(-4_800)}}, (SHRINK, 80)),  # no offset
    ("total_exposure", shares(100), {"positions": {OTHER.id: D(5_000)}}, (REFUSE, 0)),
    # futures margin is at most 20%: 20,000
    ("futures_margin", order(leg(ES, BUY, 4), limit="1000"), {}, (ALLOW, 4)),
    ("futures_margin", order(leg(ES, SELL, 5), limit="1000"), {}, (SHRINK, 4)),
    ("futures_margin", order(leg(ES, BUY, 1), limit="1000"), {"positions": {ES.id: D(4)}}, (REFUSE, 0)),
    # 10% against us loses at most 5%: 5,000
    ("loss_in_a_move", shares(1_000), {}, (ALLOW, 1_000)),
    ("loss_in_a_move", shares(1_001), {}, (SHRINK, 1_000)),
    ("loss_in_a_move", shares(1_000), {"positions": {OTHER.id: D(500)}}, (SHRINK, 800)),
    ("loss_in_a_move", shares(1_000), {"positions": {OTHER.id: D(-500)}}, (SHRINK, 800)),  # no offset
    ("loss_in_a_move", shares(1), {"positions": {OTHER.id: D(2_500)}}, (REFUSE, 0)),
    # a sold call at 2: up 5 it is worth 2 + 2.5 + 0.625 = 5.125, or 5 at expiry. 312.50 is lost.
    ("loss_in_a_move", order(leg(CALL_50, SELL, 17), limit="2"), {}, (SHRINK, 16)),
    # a bought call loses at most its price: 200
    ("loss_in_a_move", order(leg(CALL_50, BUY, 26), limit="2"), {}, (SHRINK, 25)),
    ("undefined_risk", order(leg(CALL_50, SELL, 1), limit="2"), {"positions": {ACME.id: D(100)}}, (ALLOW, 1)),
    ("undefined_risk", order(leg(CALL_50, SELL, 3), limit="2"), {"positions": {ACME.id: D(200)}}, (SHRINK, 2)),
    ("undefined_risk", order(leg(CALL_50, SELL, 1), limit="2"), {}, (REFUSE, 0)),
    ("undefined_risk", order(leg(CALL_50, SELL, 2), leg(CALL_60, BUY, 2), limit="-1.50"), {}, (ALLOW, 2)),
    ("undefined_risk", order(leg(CALL_50, SELL, 1), leg(CALL_60, BUY, 2), limit="-1"), {}, (ALLOW, 1)),
    ("undefined_risk", order(leg(CALL_50, SELL, 2), leg(CALL_60, BUY, 1), limit="-3.50"), {}, (REFUSE, 0)),
    # a call that ends earlier protects nothing afterwards
    ("undefined_risk", order(leg(CALL_50, SELL, 1), leg(EARLY_CALL, BUY, 1), limit="-1.90"), {}, (REFUSE, 0)),
    # both of two sold calls count, although one ends earlier
    ("undefined_risk", order(leg(CALL_50, SELL, 1), limit="2"), {"positions": {ACME.id: D(100), EARLY_CALL.id: D(-1)}}, (REFUSE, 0)),
    # cover that is only on order may never come, and cover that is being used is not free
    ("undefined_risk", order(leg(CALL_50, SELL, 1), limit="2"), {"working": (working(leg(ACME, BUY, 100)),)}, (REFUSE, 0)),
    (
        "undefined_risk", order(leg(CALL_50, SELL, 1), limit="2"),
        {"positions": {ACME.id: D(100)}, "working": (working(leg(CALL_60, SELL, 1), limit="0.5"),)}, (REFUSE, 0),
    ),
    # closing
    ("position", close(100), {"positions": {ACME.id: D(100)}}, (ALLOW, 100)),
    ("position", close(100), {"positions": {ACME.id: D(70)}}, (SHRINK, 70)),
    (
        "position", close(100),
        {"positions": {ACME.id: D(100)}, "working": (working(leg(ACME, SELL, 60, opens=False)),)}, (SHRINK, 40),
    ),
    ("position", close(100), {}, (REFUSE, 0)),
    ("position", close(100), {"positions": {ACME.id: D(-100)}}, (REFUSE, 0)),
    ("position", order(leg(ACME, SELL, 10)), {"positions": {ACME.id: D(5)}}, (REFUSE, 0)),
    ("position", shares(10), {"positions": {ACME.id: D(5)}}, (ALLOW, 10)),
]  # fmt: skip


@pytest.mark.parametrize(("name", "intent", "changes", "expected"), SIZES)
def test_rules_that_answer_with_a_size(
    name: str, intent: OrderIntent, changes: dict[str, Any], expected: tuple[Outcome, int]
) -> None:
    changes = dict(changes)
    volume = changes.pop("volume", None)
    state = world() if volume is None else with_facts(ACME, daily_volume=D(volume))
    assert check(name, intent, replace(state, **changes)) == expected


# ---- rules that answer yes or no ----

HALT = {ACME.id: frozenset({EventKind.HALT})}
BROKER = {ACME.id: frozenset({EventKind.BROKER})}
SHORT = {ACME.id: frozenset({EventKind.SHORT_SALE})}
SENT = working(leg(OTHER, BUY, 1), intent=BUY_100.intent_id)
SAME = working(leg(ACME, BUY, 7), strategy=STRATEGY)
OLD, FRESH = NOW - timedelta(seconds=5, microseconds=1), NOW - timedelta(seconds=5)
SPREAD_ORDER = order(leg(CALL_50, BUY, 1), leg(CALL_60, SELL, 1), limit="1.53")

ANSWERS: list[tuple[str, OrderIntent, RiskSnapshot, bool]] = [
    ("mode", BUY_100, world(), True),
    ("mode", replace(BUY_100, mode=Mode.BACKTEST), world(), True),
    ("mode", replace(BUY_100, mode=Mode.LIVE), world(), False),
    ("duplicate", BUY_100, world(), True),
    ("duplicate", BUY_100, world(working=(SENT,)), False),
    ("duplicate", BUY_100, world(working=(replace(SENT, sent=False),)), True),
    ("duplicate", BUY_100, world(working=(SAME,)), False),
    ("duplicate", BUY_100, world(working=(replace(SAME, strategy_version_id=uuid4()),)), True),
    ("price", shares(1, limit="51"), world(), True),
    ("price", shares(1, limit="51.01"), world(), False),
    ("price", shares(1, limit="48.99"), world(), False),
    ("price", shares(1, limit=None), world(), False),
    ("price", shares(1, limit="0"), world(), False),
    ("price", BUY_100, with_facts(ACME, known_at=FRESH), True),
    ("price", BUY_100, with_facts(ACME, known_at=OLD), False),
    ("price", BUY_100, with_facts(ACME, known_at=NOW + timedelta(seconds=2)), False),
    ("price", BUY_100, with_facts(OTHER, known_at=OLD), True),
    ("price", SPREAD_ORDER, world(), True),
    ("price", replace(SPREAD_ORDER, limit_price=D("1.54")), world(), False),
    ("price", replace(SPREAD_ORDER, limit_price=D("-1.50")), world(), False),
    ("blocked", BUY_100, world(), True),
    ("blocked", BUY_100, world(blocked=("Trading is paused.",)), False),
    ("fresh_prices", BUY_100, world(), True),
    ("fresh_prices", BUY_100, with_facts(OTHER, known_at=OLD), True),
    ("fresh_prices", BUY_100, replace(with_facts(OTHER, known_at=OLD), positions={OTHER.id: D(1)}), False),
    ("fresh_prices", BUY_100, replace(with_facts(OTHER, known_at=OLD), working=(working(leg(OTHER, BUY, 1)),)), False),
    ("fresh_prices", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(ACME, known_at=OLD), False),
    ("restrictions", BUY_100, world(), True),
    ("restrictions", BUY_100, world(restrictions=HALT), False),
    ("restrictions", BUY_100, world(restrictions=BROKER), False),
    ("restrictions", BUY_100, world(restrictions=SHORT), True),
    ("restrictions", order(leg(ACME, SELL, 1)), world(restrictions=SHORT), False),
    ("option_spread", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, bid=D("1.90"), ask=D("2.10")), True),
    ("option_spread", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, bid=D("1.89"), ask=D("2.10")), False),
    ("option_spread", BUY_100, with_facts(ACME, bid=D(40), ask=D(60)), True),
    ("daily_loss", BUY_100, world(equity=D("98000.01")), True),
    ("daily_loss", BUY_100, world(equity=D(98_000)), False),
    ("drawdown", BUY_100, world(equity=D("90000.01")), True),
    ("drawdown", BUY_100, world(equity=D(90_000)), False),
    ("orders_per_minute", BUY_100, world(orders_last_minute=9), True),
    ("orders_per_minute", BUY_100, world(orders_last_minute=10), False),
    ("entries_per_day", BUY_100, world(entries_today=4), True),
    ("entries_per_day", BUY_100, world(entries_today=5), False),
    ("eligibility", BUY_100, world(), True),
    ("eligibility", order(leg(CALL_50, BUY, 1), limit="2"), world(), True),
    ("eligibility", BUY_100, with_facts(ACME, instrument=replace(ACME, currency="EUR")), False),
    ("eligibility", BUY_100, with_facts(ACME, instrument=replace(ACME, valid_to=NOW)), False),
    ("eligibility", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, instrument=replace(CALL_50, adjusted=True)), False),
    ("eligibility", order(leg(CALL_50, BUY, 1), limit="2"), world(as_of=NOW + timedelta(days=60)), False),
]  # fmt: skip


@pytest.mark.parametrize(("name", "intent", "state", "allowed"), ANSWERS)
def test_rules_that_answer_yes_or_no(
    name: str, intent: OrderIntent, state: RiskSnapshot, allowed: bool
) -> None:
    outcome, units = check(name, intent, state)
    assert outcome is (ALLOW if allowed else REFUSE)
    assert (units > 0) is allowed


def test_options_and_futures_are_blocked_in_the_owners_own_file() -> None:
    off = {"options_confirmed": False, "futures_confirmed": False}
    assert check("eligibility", BUY_100, world(), eligibility=off) == (ALLOW, 100)
    assert check("eligibility", order(leg(CALL_50, BUY, 1), limit="2"), world(), eligibility=off) == (
        REFUSE,
        0,
    )
    assert check("eligibility", order(leg(ES, BUY, 1), limit="1000"), world(), eligibility=off) == (REFUSE, 0)


def test_uncovered_options_need_the_owners_permission() -> None:
    sold = order(leg(CALL_50, SELL, 1), limit="2")
    assert check("undefined_risk", sold, world(), portfolio={"allow_undefined_risk_options": True}) == (
        ALLOW,
        1,
    )


def test_every_rule_has_an_allow_and_a_refuse_test_and_every_size_rule_a_shrink_test() -> None:
    names = {item.name for item in (*always(*limits()), *for_new_risk(*limits()))}
    sizes = {name: {case[3][0] for case in SIZES if case[0] == name} for name in names - YES_OR_NO}
    answers = {name: {case[3] for case in ANSWERS if case[0] == name} for name in YES_OR_NO}
    assert set(sizes) | set(answers) == names
    assert all(found == {ALLOW, SHRINK, REFUSE} for found in sizes.values()), sizes
    assert all(found == {True, False} for found in answers.values()), answers


# ---- a missing number is never guessed ----


@pytest.mark.parametrize(
    ("name", "intent", "state"),
    [
        ("order_value", BUY_100, world(equity=None)),
        ("order_value", BUY_100, world(equity=D("NaN"))),
        ("order_value", BUY_100, world(facts={})),
        ("price", BUY_100, with_facts(ACME, bid=None)),
        ("price", BUY_100, with_facts(ACME, bid=D(51), ask=D(50))),
        ("daily_volume", BUY_100, with_facts(ACME, daily_volume=None)),
        ("cash", BUY_100, world(cash=None)),
        ("cash", BUY_100, world(fees_per_unit=None)),
        ("cash", BUY_100, world(working=(working(leg(OTHER, BUY, 1), limit=None),))),
        ("daily_loss", BUY_100, world(day_start_equity=None)),
        ("drawdown", BUY_100, world(peak_equity=D(0))),
        ("orders_per_minute", BUY_100, world(orders_last_minute=None)),
        ("entries_per_day", BUY_100, world(entries_today=-1)),
        ("restrictions", BUY_100, world(restrictions=None)),
        ("restrictions", BUY_100, world(restrictions={})),
        ("loss_per_trade", BUY_100, world(planned_loss=D(0))),
        ("futures_margin", order(leg(ES, BUY, 1), limit="1000"), with_facts(ES, margin=None)),
        ("position_limit", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, delta=None)),
        ("position_limit", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, delta=D(2))),
        ("loss_in_a_move", order(leg(CALL_50, BUY, 1), limit="2"), with_facts(CALL_50, gamma=None)),
        ("position", BUY_100, world(account_id=uuid4())),
        ("order_value", order(Leg(ACME.id, BUY, D("1.5"), True)), world()),
    ],
)
def test_a_missing_number_makes_the_rule_fail(name: str, intent: OrderIntent, state: RiskSnapshot) -> None:
    with pytest.raises(UnknownValueError):
        rule(name).check(intent, state)


def test_how_much_of_each_limit_is_used() -> None:
    item = share()
    other = share("OTHER")
    now = snapshot(
        facts(item, "50"),
        facts(other, "20"),
        equity=D(98_000),
        peak_equity=D(112_000),
        positions={item.id: D(100)},
        working=(working(leg(other, BUY, 49)), working(leg(item, SELL, 100, opens=False))),
        orders_last_minute=3,
    )
    found = {use.rule: use for use in usage(now, limits()[1])}
    assert found["daily_loss"].used == D("0.02")
    assert found["drawdown"].used == D("0.125")
    # The working purchase counts as if it was filled. The working sale does not help yet.
    assert found["total_exposure"].used == D(5980) / D(98_000)
    assert found["position_limit"].used == D(5000) / D(98_000)
    assert found["loss_in_a_move"].used == D(598) / D(98_000)
    assert found["futures_margin"].used == 0
    assert (found["orders_per_minute"].used, found["orders_per_minute"].is_count) == (D(3), True)
    file = limits()[1]
    assert found["daily_loss"].limit == file.loss.max_daily_loss
    assert found["position_limit"].limit == file.portfolio.max_position


def test_a_gain_uses_nothing_and_what_is_not_known_is_not_zero() -> None:
    gain = {use.rule: use.used for use in usage(snapshot(equity=D(101_000)), limits()[1])}
    assert (gain["daily_loss"], gain["drawdown"], gain["total_exposure"]) == (D(0), D(0), D(0))
    lost = {use.rule: use.used for use in usage(snapshot(equity=None), limits()[1])}
    assert [lost.pop("orders_per_minute"), set(lost.values())] == [0, {None}]
    item = share()
    price_missing = {use.rule: use.used for use in usage(snapshot(positions={item.id: D(1)}), limits()[1])}
    assert (price_missing["total_exposure"], price_missing["daily_loss"]) == (None, D(0))
