from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest
from history_samples import CALENDAR, END, NOW, START, clean, names

from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Finding, RawBar, Severity
from quantdesk.history.quality import check_bars
from quantdesk.instruments.models import Kind

type Bars = list[RawBar]


def check(bars: Bars, timeframe: Timeframe = Timeframe.M5, kind: Kind = Kind.ETF) -> list[Finding]:
    return check_bars(bars, timeframe, kind, START, END, CALENDAR, NOW)


@pytest.mark.parametrize("timeframe", list(Timeframe))
def test_clean_data_has_no_findings(timeframe: Timeframe) -> None:
    assert check(clean(timeframe), timeframe) == []


def scale(bar: RawBar, factor: str) -> RawBar:
    prices = {name: getattr(bar, name) * D(factor) for name in ("open", "high", "low", "close")}
    return replace(bar, **{name: price.quantize(D("0.01")) for name, price in prices.items()})


def swap(bars: Bars) -> Bars:
    bars[10], bars[11] = bars[11], bars[10]
    return bars


def change(index: int, edit: Callable[[RawBar], RawBar]) -> Callable[[Bars], Bars]:
    def apply(bars: Bars) -> Bars:
        bars[index] = edit(bars[index])
        return bars

    return apply


def frozen(bars: Bars) -> Bars:
    for index in range(21, 45):
        bars[index] = replace(bars[20], start=bars[index].start, end=bars[index].end)
    return bars


PLANTED: list[tuple[str, Severity, Callable[[Bars], Bars]]] = [
    ("order", Severity.ERROR, swap),
    ("duplicate", Severity.ERROR, lambda b: [*b[:10], b[9], *b[10:]]),
    ("impossible", Severity.ERROR, change(10, lambda b: replace(b, high=b.low - 1))),
    ("impossible", Severity.ERROR, change(10, lambda b: replace(b, low=b.high))),
    ("not_positive", Severity.ERROR, change(10, lambda b: replace(b, low=D(0)))),
    ("volume", Severity.ERROR, change(10, lambda b: replace(b, volume=D(-1)))),
    ("not_a_number", Severity.ERROR, change(10, lambda b: replace(b, close=D("NaN")))),
    (
        "precision",
        Severity.ERROR,
        change(10, lambda b: replace(b, close=b.close + D("0.0000001"), high=b.high + 1)),
    ),
    ("time", Severity.ERROR, change(10, lambda b: replace(b, start=b.start + timedelta(minutes=2)))),
    (
        "time",
        Severity.ERROR,
        lambda b: [replace(x, start=x.start + timedelta(hours=5), end=x.end + timedelta(hours=5)) for x in b],
    ),
    ("time", Severity.ERROR, change(10, lambda b: replace(b, end=b.end + timedelta(minutes=5)))),
    ("spike", Severity.SUSPICIOUS, change(100, lambda b: scale(b, "1.3"))),
    ("jump", Severity.SUSPICIOUS, lambda b: [*b[:100], *(scale(x, "0.1") for x in b[100:])]),
    ("frozen", Severity.SUSPICIOUS, frozen),
    ("no_volume", Severity.SUSPICIOUS, change(10, lambda b: replace(b, volume=D(0), high=b.high + 1))),
    ("missing", Severity.NOTICE, lambda b: [*b[:10], *b[13:]]),
    ("missing", Severity.NOTICE, lambda _: []),
]


@pytest.mark.parametrize(("name", "severity", "damage"), PLANTED)
def test_each_planted_error_is_caught(name: str, severity: Severity, damage: Callable[[Bars], Bars]) -> None:
    findings = check(damage(clean()))
    assert name in names(findings)
    assert next(f for f in findings if f.check == name).severity is severity


def test_the_place_is_told_in_the_time_of_the_stock_market() -> None:
    bars = clean(Timeframe.M5)
    bars[0] = replace(bars[0], low=D(0))
    detail = check(bars)[0].detail
    assert detail.endswith(f"First at {bars[0].start.date()} 09:30 in New York.")


def test_a_bar_from_the_future_is_caught() -> None:
    early = START + timedelta(days=3)
    assert "future" in names(check_bars(clean(), Timeframe.M5, Kind.ETF, START, END, CALENDAR, early))


def test_missing_bars_are_counted_and_located() -> None:
    bars = clean()
    (gap,) = check([*bars[:10], *bars[13:50], *bars[51:]])
    assert gap.count == 4
    assert gap.first_at == bars[10].start
    assert (
        f"{bars[10].start.astimezone(ZoneInfo('America/New_York')):%Y-%m-%d %H:%M} in New York" in gap.detail
    )


def test_only_futures_may_have_prices_below_zero() -> None:
    down = [
        replace(b, open=b.open - 1000, high=b.high - 1000, low=b.low - 1000, close=b.close - 1000)
        for b in clean()
    ]
    assert "not_positive" in names(check(down))
    assert "not_positive" not in names(check(down, kind=Kind.FUTURE))
