from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D

import pytest
from hypothesis import given
from hypothesis import strategies as st
from live_samples import CALENDAR, MINUTE, OPEN, SECOND, SESSION, SPY, combined, minutes

from quantdesk.core.domain import Bar, Timeframe
from quantdesk.livedata.aggregator import BarBuilder, InstrumentFeed
from quantdesk.livedata.models import Trade


def trade(at: datetime, price: str, size: str = "1") -> Trade:
    return Trade(SPY, D(price), D(size), at, at)


def test_trades_become_one_bar_with_exact_values() -> None:
    builder = BarBuilder(SPY, Timeframe.M1, CALENDAR)
    for seconds, price, size in (
        (0, "10.00", "5"),
        (20, "10.50", "1"),
        (30, "9.75", "2"),
        (59, "10.10", "4"),
    ):
        assert builder.add_trade(trade(OPEN + seconds * SECOND, price, size))
    assert builder.close(OPEN + 59 * SECOND, now=OPEN + 59 * SECOND) == []
    (bar,) = builder.close(OPEN + MINUTE, now=OPEN + 61 * SECOND)
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (
        D("10.00"),
        D("10.50"),
        D("9.75"),
        D("10.10"),
        D(12),
    )
    assert (bar.start, bar.end, bar.available_at) == (OPEN, OPEN + MINUTE, OPEN + 61 * SECOND)


def test_a_trade_on_the_border_belongs_to_the_next_bar() -> None:
    builder = BarBuilder(SPY, Timeframe.M1, CALENDAR)
    builder.add_trade(trade(OPEN + MINUTE, "11"))
    assert builder.close(OPEN + MINUTE, now=OPEN + MINUTE) == []
    (bar,) = builder.close(OPEN + 2 * MINUTE, now=OPEN + 2 * MINUTE)
    assert bar.start == OPEN + MINUTE


@given(st.permutations(range(6)))
def test_the_order_of_arrival_does_not_matter(order: list[int]) -> None:
    trades = [trade(OPEN + n * 10 * SECOND, str(100 + n * (-1) ** n)) for n in range(6)]
    builder = BarBuilder(SPY, Timeframe.M1, CALENDAR)
    for index in order:
        builder.add_trade(trades[index])
    (bar,) = builder.close(OPEN + MINUTE, now=OPEN + MINUTE)
    assert (bar.open, bar.close, bar.high, bar.low) == (D(100), D(95), D(104), D(95))


def test_a_late_trade_never_changes_a_finished_bar() -> None:
    builder = BarBuilder(SPY, Timeframe.M1, CALENDAR)
    builder.add_trade(trade(OPEN, "10"))
    builder.close(OPEN + MINUTE, now=OPEN + MINUTE)
    assert builder.add_trade(trade(OPEN + 30 * SECOND, "99")) is False
    assert builder.close(OPEN + 2 * MINUTE, now=OPEN + 2 * MINUTE) == []


def test_trades_outside_regular_hours_and_silent_minutes_make_no_bar() -> None:
    builder = BarBuilder(SPY, Timeframe.M1, CALENDAR)
    assert builder.add_trade(trade(OPEN - SECOND, "10")) is False
    assert builder.add_trade(trade(SESSION.closes, "10")) is False
    assert builder.close(SESSION.closes, now=SESSION.closes) == []


@pytest.mark.parametrize("timeframe", [Timeframe.M5, Timeframe.M15, Timeframe.M30, Timeframe.H1])
def test_larger_bars_equal_a_plain_calculation(timeframe: Timeframe) -> None:
    bars = minutes()
    builder, built = BarBuilder(SPY, timeframe, CALENDAR), []
    for bar in bars:
        builder.add_bar(bar)
        built += builder.close(bar.end, now=bar.end)
    assert built == combined(bars, timeframe)


def feed_until(feed: InstrumentFeed, bars: list[Bar]) -> list[tuple[Timeframe, Bar]]:
    out = []
    for bar in bars:
        feed.trade(trade(bar.start, str(bar.open), str(bar.volume)))
        feed.trade(trade(bar.start + 20 * SECOND, str(bar.low), "0"))
        feed.trade(trade(bar.start + 40 * SECOND, str(bar.high), "0"))
        feed.trade(trade(bar.end - SECOND, str(bar.close), "0"))
        out += feed.close(bar.end, now=bar.end)
    return out


def test_bars_wait_behind_a_gap_and_come_out_in_order() -> None:
    bars, feed = minutes()[:20], InstrumentFeed(SPY, CALENDAR)
    before = feed_until(feed, bars[:7])
    feed.open_gap(bars[7].start, now=bars[9].start + 30 * SECOND)  # it came back in the middle of minute 10
    assert feed.gap == (bars[7].start, bars[9].end)
    assert feed_until(feed, bars[9:15]) == []  # nothing may overtake the gap
    now = bars[14].end + SECOND
    after = feed.fill(bars[7:10], now=now)
    minutes_out = [bar for timeframe, bar in before + after if timeframe is Timeframe.M1]
    assert [replace(bar, available_at=bar.end) for bar in minutes_out] == bars[:15]
    fives = [replace(b, available_at=b.end) for timeframe, b in before + after if timeframe is Timeframe.M5]
    assert fives == combined(bars[:15], Timeframe.M5)
    assert {bar.available_at for _, bar in after} == {now}  # nobody could know them earlier
    assert feed.gap is None
