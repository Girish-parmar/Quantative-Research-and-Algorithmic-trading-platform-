"""The backtest uses the same loop, risk and ledger as paper trading. Only the clock and prices differ."""

from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from backtest_samples import BEGIN, CALENDAR, CLOSE, average, day_bars, noise, play, prepared, waves
from engine_samples import compare, rules
from hypothesis import given, settings
from hypothesis import strategies as st
from order_samples import ACME, OTHER

from quantdesk.backtest.errors import BacktestError
from quantdesk.backtest.models import Kind, Past, Result, Setup
from quantdesk.backtest.service import PastTerms
from quantdesk.core.domain import Bar, Side, Timeframe
from quantdesk.costs.service import CostService
from quantdesk.execution.engine import Engine


def daily(**changes: Any) -> dict[str, Any]:
    """Buys above its average and leaves below it. Small enough that no limit makes it smaller."""
    return rules(
        **{
            "timeframe": "1d", "entry": compare(CLOSE, ">", average(5)),
            "exit": compare(CLOSE, "<", average(5)), "stop_loss_pct": None,
            "sizing": {"method": "share_of_equity", "share": 0.009},
        } | changes
    )  # fmt: skip


def numbers(found: Result) -> tuple[Any, ...]:
    return [(t.opened_at, t.closed_at, t.result) for t in found.lines], [d.equity for d in found.days]


# ---- when an order is filled ----


async def test_a_signal_fills_no_earlier_than_the_next_bar() -> None:
    bars = day_bars([100] * 50 + [110] * 10)
    found = await play(daily(entry=compare(CLOSE, ">", 105), exit=compare(CLOSE, "<", 50)), bars, 45)
    (fill,) = found.fills
    signal = next(bar for bar in bars if bar.close > 105)
    after = bars[bars.index(signal) + 1]
    assert signal.end < after.start < fill.at < after.start + timedelta(minutes=1)
    assert after.open < fill.price <= after.open * D("1.002")  # the next open, with spread and size


@settings(max_examples=12, deadline=None)
@given(st.integers(0, 10_000))
async def test_no_fill_is_ever_in_the_bar_of_its_signal(seed: int) -> None:
    bars = day_bars(noise(90, seed))
    found = await play(daily(), bars)
    ends = {bar.start: bar.end for bar in bars}
    for fill in found.fills:
        assert fill.bar_time is not None
        assert fill.at > ends[fill.bar_time]


async def test_later_prices_change_nothing_before_them() -> None:
    closes = noise(140, 3)
    all_of_it = await play(daily(), day_bars(closes))
    cut = await play(daily(), day_bars(closes[:100]))
    other = await play(daily(), day_bars(closes[:100] + [value * 3 for value in closes[100:]]))
    days = len(cut.days)
    assert days == 61
    assert cut.days == all_of_it.days[:days] == other.days[:days]
    before = cut.days[-1].day
    assert [f for f in all_of_it.fills if f.at.date() <= before] == list(cut.fills)


def test_only_finished_bars_are_known() -> None:
    bars = day_bars(waves(60))
    past = Past(Timeframe.D1, {ACME.id: tuple(bars)}, CALENDAR)
    just_before, end = bars[30].end - timedelta(seconds=1), bars[30].end
    assert past.known(ACME.id, just_before, 500).close[-1] == float(bars[29].close)
    assert past.known(ACME.id, end, 500).close[-1] == float(bars[30].close)
    assert len(past.known(ACME.id, end, 10).close) >= 10
    assert past.behind(ACME.id, end) == 0
    gap = Past(Timeframe.D1, {ACME.id: tuple(bars[:28]), OTHER.id: tuple(bars)}, CALENDAR)
    assert gap.behind(ACME.id, end) == 3


def test_volume_and_volatility_come_from_the_days_before() -> None:
    bars = day_bars(waves(60))
    past = Past(Timeframe.D1, {ACME.id: tuple(bars)}, CALENDAR)
    loud = [replace(bar, volume=D(10**9)) if n >= 40 else bar for n, bar in enumerate(bars)]
    changed = Past(Timeframe.D1, {ACME.id: tuple(loud)}, CALENDAR)
    inside = bars[40].start + timedelta(hours=1)
    assert past.daily(ACME.id, inside) == changed.daily(ACME.id, inside)
    assert past.daily(ACME.id, inside).volume == 10**7
    assert past.daily(ACME.id, bars[10].start).volume is None  # not a month yet
    assert changed.daily(ACME.id, bars[41].start) != past.daily(ACME.id, bars[41].start)


def test_an_old_month_is_no_normal_month() -> None:
    bars = day_bars(waves(60))
    past = Past(Timeframe.D1, {ACME.id: tuple(bars[:30] + bars[45:])}, CALENDAR)
    assert past.daily(ACME.id, bars[30].start).volume is not None
    assert past.daily(ACME.id, bars[45].start).volume is None


# ---- two engines ----


MANY = [
    {},
    {"entry": compare(CLOSE, ">", 1), "exit": compare(CLOSE, ">", average(5))},  # often both are true
]


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("changes", MANY)
async def test_the_fast_version_agrees_when_costs_are_zero(
    seed: int, side: str, changes: dict[str, Any]
) -> None:
    # A short sale without a stop is refused. This stop is too far away to be reached.
    document = daily(
        legs=[{"kind": "share", "side": side}], stop_loss_pct=0.5 if side == "sell" else None, **changes
    )
    bars = day_bars(noise(200, seed))
    event = await play(document, bars, cost_multiple=D(0))
    fast = await play(document, bars, cost_multiple=D(0), kind=Kind.FAST)
    assert len(event.lines) >= 5
    assert [(t.side, t.closed_at is None, t.result) for t in event.lines] == [
        (t.side, t.closed_at is None, t.result) for t in fast.lines
    ]
    assert [t.opened_at.date() for t in event.lines] == [t.opened_at.date() for t in fast.lines]
    assert [day.day for day in event.days] == [day.day for day in fast.days]
    for one, two in zip(event.days, fast.days, strict=True):
        assert one.equity == pytest.approx(two.equity, abs=1e-6)
    assert event.metrics.sharpe == pytest.approx(fast.metrics.sharpe, abs=1e-6)
    assert event.fees == event.slippage == 0


@pytest.mark.parametrize(("stop", "most"), [(None, 5), (0.5, 5), (None, 1)])
async def test_they_also_agree_for_two_symbols_and_short_bars(stop: float | None, most: int) -> None:
    """With a stop that is never reached, the event version also looks inside the bars."""
    days = CALENDAR.sessions(
        datetime.fromisoformat("2025-01-02T00:00:00+00:00"),
        datetime.fromisoformat("2025-02-20T00:00:00+00:00"),
    )
    bars: dict[UUID, list[Bar]] = {}
    for item, seed in ((ACME.id, 1), (OTHER.id, 2)):
        times = [pair for day in days for pair in day.bar_times(Timeframe.H1)]
        prices = noise(len(times) + 1, seed, 0.004)
        bars[item] = [
            Bar(item, a, b, b, D(str(x)), D(str(max(x, y))), D(str(min(x, y))), D(str(y)), D(10**6))
            for (a, b), x, y in zip(times, prices, prices[1:], strict=False)
        ]  # fmt: skip
    document = daily(
        timeframe="1h", universe=["ACME", "OTHR"], stop_loss_pct=stop, limits={"max_entries_per_day": most}
    )
    given: dict[str, Any] = {"first": 180, "cost_multiple": D(0)}
    event, fast = await play(document, bars, **given), await play(document, bars, kind=Kind.FAST, **given)
    assert len(event.lines) > (10 if most > 1 else 5)
    assert sorted((t.symbol, t.result or 0) for t in event.lines) == sorted(
        (t.symbol, t.result or 0) for t in fast.lines
    )
    assert [d.equity for d in event.days] == pytest.approx([d.equity for d in fast.days], abs=1e-6)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"sizing": {"method": "fixed_quantity", "quantity": 1}}, "share_of_equity"),
        ({"exit": compare({"measure": "position_loss_pct"}, ">", 0.1)}, "prices and indicators"),
        ({"legs": [{"kind": "share", "side": "sell"}]}, "no end"),
    ],
)
async def test_the_fast_version_refuses_what_it_cannot_do(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(BacktestError, match=reason):
        await play(daily(**changes), day_bars(waves()), kind=Kind.FAST)


async def test_the_fast_version_says_what_it_leaves_out() -> None:
    found = await play(daily(stop_loss_pct=0.05), day_bars(waves()), kind=Kind.FAST)
    text = " ".join(found.notes)
    assert "first look" in text
    assert "stop" in text


# ---- costs ----


async def test_higher_costs_never_help() -> None:
    bars = day_bars(noise(200, 5))
    results = [await play(daily(), bars, cost_multiple=D(n)) for n in range(4)]
    ends = [found.days[-1].equity for found in results]
    assert ends == sorted(ends, reverse=True)
    assert len(set(ends)) == 4
    assert [found.slippage > 0 for found in results] == [False, True, True, True]
    assert results[1].fees < results[2].fees


async def test_every_cost_grows_with_the_multiple() -> None:
    bars = day_bars(noise(60, 1))
    past, seen = Past(Timeframe.D1, {ACME.id: tuple(bars)}, CALENDAR), []
    for times in (1, 4):
        setup = Setup(uuid4(), {}, date(2025, 1, 2), date(2025, 5, 1), D(1), D(times), spread=D("0.002"))
        terms = PastTerms(setup, past, CostService.load())
        quote = terms.shown(ACME, D(100), D(10**6), bars[50].start)
        assert quote.bid == 100 - D("0.1") * times
        assert quote.ask == 100 + D("0.1") * times
        price = await terms.price(ACME, Side.BUY, D(500_000), quote)
        fees = await terms.fees(ACME, Side.SELL, D(500_000), D(100), bars[50].start)
        assert price is not None
        assert fees is not None
        seen.append((price - quote.ask, fees))
    assert seen[0][0] > D("0.1")
    assert seen[1][0] == pytest.approx(4 * seen[0][0], abs=D("0.05"))
    assert seen[1][1] == 4 * seen[0][1] > 0


async def test_the_result_is_the_ledger() -> None:
    """Profit is what the trades brought after fees, plus what is still open."""
    found = await play(daily(), day_bars(noise(200, 5)))
    closed = sum((line.result or D(0)) for line in found.lines if line.closed_at)
    assert found.trades.result == closed
    assert found.fees > 0
    if all(line.closed_at for line in found.lines):
        assert found.days[-1].equity == pytest.approx(100_000 + float(closed), abs=1e-6)


async def test_a_short_position_pays_for_the_borrowed_shares() -> None:
    document = daily(
        legs=[{"kind": "share", "side": "sell"}], entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1),
        stop_loss_pct=0.5,
    )  # fmt: skip
    bars = day_bars([100.0] * 80, wide=0)
    free = await play(document, bars, borrow_rate=D(0))
    paid = await play(document, bars, borrow_rate=D("0.10"))
    nights = (paid.days[-1].day - paid.fills[0].at.date()).days
    lost = free.days[-1].equity - paid.days[-1].equity
    assert lost == pytest.approx(100 * 100 * 0.10 * nights / 360, rel=0.01)  # 8 shares count as 100
    assert paid.fees == free.fees > 0
    assert paid.borrowing == pytest.approx(D(str(lost)), abs=D("0.01"))


# ---- inside a bar ----


async def test_a_stop_sells_soon_after_it_is_reached() -> None:
    closes = [100.0] * 50 + [101.0] * 3 + [80.0] + [80.0] * 5
    bars = day_bars(closes)
    fall = next(n for n, bar in enumerate(bars) if bar.close == 80)
    bars[fall] = replace(bars[fall], open=D(101), high=D("101.5"))
    document = daily(entry=compare(CLOSE, ">", 100.5), exit=compare(CLOSE, "<", 1), stop_loss_pct=0.05)
    found = await play(document, bars, 45)
    line = found.lines[0]
    assert line.closed_at is not None
    assert line.closed_at.date() == bars[fall].start.date()
    assert line.result is not None
    assert -0.065 < float(line.result / line.paid) < -0.05


async def test_a_gap_is_not_hidden() -> None:
    """The price opens far below the stop, so the loss is much larger than the stop."""
    bars = day_bars([100.0] * 50 + [101.0] * 3 + [80.0] * 6)
    fall = next(n for n, bar in enumerate(bars) if bar.close == 80)
    bars[fall] = replace(bars[fall], open=D(80), high=D(81), low=D(79))
    document = daily(entry=compare(CLOSE, ">", 100.5), exit=compare(CLOSE, "<", 1), stop_loss_pct=0.05)
    line = (await play(document, bars, 45)).lines[0]
    assert line.result is not None
    assert float(line.result / line.paid) < -0.19


async def test_the_worse_side_of_a_bar_comes_first() -> None:
    """The bar reaches the stop and the target. Nobody knows which was first, so the stop counts."""
    bars = day_bars([100.0] * 50 + [101.0] * 8)
    wide = next(n for n, bar in enumerate(bars) if bar.close == 101) + 2
    bars[wide] = replace(bars[wide], open=D(101), high=D(115), low=D(90))
    document = daily(
        entry=compare(CLOSE, ">", 100.5), exit=compare({"measure": "position_profit_pct"}, ">", 0.05),
        stop_loss_pct=0.05,
    )  # fmt: skip
    line = (await play(document, bars, 45)).lines[0]
    assert line.result is not None
    assert line.result < 0


async def test_an_order_cannot_take_more_than_a_part_of_the_volume() -> None:
    bars = [replace(bar, volume=D(0)) if n > 45 else bar for n, bar in enumerate(day_bars(waves(60)))]
    found = await play(daily(entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1)), bars, 45)
    assert all(fill.at < bars[46].start for fill in found.fills)


async def test_a_small_bar_fills_only_a_tenth_of_its_volume_once() -> None:
    bars = [replace(bar, volume=D(50)) if n > 45 else bar for n, bar in enumerate(day_bars(waves(60)))]
    found = await play(daily(entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1)), bars, 46)
    assert found.fills
    by_day = Counter({fill.at.date(): 0 for fill in found.fills})
    for fill in found.fills:
        by_day[fill.at.date()] += int(fill.quantity)
    assert max(by_day.values()) == 5


@pytest.mark.parametrize("method", ["twap", "tranches", "limit_chase"])
async def test_an_entry_in_parts_is_played_too(method: str) -> None:
    timing = {"twap": {"slices": 3, "duration_minutes": 6}, "tranches": {"slices": 3}, "limit_chase": {}}
    document = daily(
        entry=compare(CLOSE, ">", 1),
        exit=compare(CLOSE, "<", 1),
        execution={"method": method} | timing[method],
    )
    found = await play(document, day_bars([100.0] * 50, wide=0), 45)
    buys = [fill for fill in found.fills if fill.side is Side.BUY]
    assert sum(fill.quantity for fill in buys) in (8, 9)
    assert len(buys) == (1 if method == "limit_chase" else 3)


async def test_an_entry_follows_the_usual_volume_of_past_days() -> None:
    days = CALENDAR.sessions(BEGIN, BEGIN + timedelta(days=50))
    times = [pair for day in days for pair in day.bar_times(Timeframe.M15)]
    bars = [Bar(ACME.id, a, b, b, D(100), D(100), D(100), D(100), D(10**6)) for a, b in times]
    document = daily(
        timeframe="15m", entry=compare(CLOSE, ">", 1), exit=compare(CLOSE, "<", 1),
        execution={"method": "vwap", "slices": 3, "duration_minutes": 30},
    )  # fmt: skip
    found = await play(document, bars, len(bars) - 26)
    assert [fill.quantity for fill in found.fills] == [3, 3, 2]
    assert found.fills[-1].at - found.fills[0].at >= timedelta(minutes=19)


# ---- what is told about it ----


async def test_the_owners_limits_count_and_refusals_are_shown() -> None:
    found = await play(daily(sizing={"method": "share_of_equity", "share": 0.5}), day_bars(waves()))
    assert max(line.paid for line in found.lines) <= D(1_010)  # without a stop, 1% can be lost
    none = await play(daily(), day_bars(waves(), volume=0))
    assert not none.fills
    assert none.refused


async def test_buying_and_holding_is_always_beside_it() -> None:
    bars = day_bars([100.0] * 41 + [100.0 + n for n in range(1, 60)])
    found = await play(daily(), bars)
    assert found.benchmark.total_return == pytest.approx(float(bars[-1].close / bars[40].open) - 1, abs=1e-9)
    assert len(found.benchmark_days) == len(found.days)


async def test_the_same_test_gives_the_same_answer() -> None:
    bars = day_bars(noise(120, 9))
    first, second = await play(daily(), bars), await play(daily(), bars)
    assert numbers(first) == numbers(second)
    assert first.data == second.data


async def test_an_error_in_the_loop_ends_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """In the trader the loop goes on after an error. A test that goes on would hide it."""

    async def broken(*_: object) -> None:
        raise ValueError("broken")

    monkeypatch.setattr(Engine, "turn", broken)
    with pytest.raises(RuntimeError, match="did not look"):
        await play(daily(), day_bars(waves()))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"start": date(2029, 1, 1)}, "no prices"),
        ({"start": date(2025, 5, 1), "end": date(2025, 4, 1)}, "before it starts"),
        ({"cash": D(0)}, "cash"),
        ({"cost_multiple": D(-1)}, "costs"),
        ({"spread": D("0.2")}, "spread"),
        ({"borrow_rate": D(-1)}, "borrow"),
    ],
)
async def test_impossible_wishes_are_refused(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(BacktestError, match=reason):
        await play(daily(), day_bars(waves()), **changes)


async def test_options_cannot_be_tested_without_their_past_prices() -> None:
    leg = {
        "kind": "option",
        "side": "sell",
        "right": "put",
        "delta": 0.3,
        "days_to_expiry": {"min": 20, "max": 40},
    }
    with pytest.raises(BacktestError, match="past prices of options"):
        await prepared(daily(legs=[leg]), {ACME.id: day_bars(waves())})
