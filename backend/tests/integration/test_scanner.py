"""Scans in the real database: the same answer as a strategy, ranking, problems and speed."""

import asyncio
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from time import perf_counter
from uuid import UUID, uuid4

import numpy as np
import pytest
from history_samples import store_quickly
from integration_helpers import add_share, browser, sign_in
from option_samples import CALENDAR, SOURCE, at, save_daily_bars

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.indicators.models import Bars
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.market_events.models import EventKind, NewEvent
from quantdesk.parameters.models import Definition, ParameterType, Space
from quantdesk.scanner.conditions import Number, PriceValue, View, parse
from quantdesk.scanner.errors import ConditionError, ScanError
from quantdesk.scanner.models import TIME_BUDGET, ScanDraft
from quantdesk.scanner.service import ScannerService

LAST = date(2026, 3, 2)
NOW = at(LAST, 18)
CROSS = {
    "all": [
        {
            "left": {"indicator": "ema", "period": "$fast"},
            "op": ">",
            "right": {"indicator": "sma", "period": "$slow"},
        },
        {"left": {"price": "close"}, "op": ">", "right": 20},
    ]
}  # fmt: skip
SPACE = Space(
    (
        Definition("fast", ParameterType.INT, 10, min=2, max=50, step=1),
        Definition("slow", ParameterType.INT, 30, min=5, max=200, step=5),
    )
)


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


def days_since(first: date) -> list[date]:
    return [s.opens.date() for s in CALENDAR.sessions(at(first, 0), at(LAST, 23))]


def walk(count: int, seed: int, start: float = 100) -> list[float]:
    steps = np.random.default_rng(seed).normal(0, 0.015, count)
    return list((start * np.exp(np.cumsum(steps))).tolist())


async def save(container: Container, share: UUID, days: Sequence[date], closes: Sequence[float]) -> None:
    rows = [[c, c, c, c] for c in closes]
    await save_daily_bars(container, share, at(days[0], 0), at(days[-1], 23), rows)


def draft(shares: Sequence[UUID], condition: object = None, **changes: object) -> ScanDraft:
    values: dict[str, object] = {
        "name": "Trend", "condition": parse(condition or CROSS), "rank_by": None, "highest_first": True,
        "instrument_ids": tuple(shares), "timeframe": Timeframe.D1, "source": SOURCE, "prices": "raw",
        "space": SPACE, "values": {},
    }  # fmt: skip
    return ScanDraft(**(values | changes))  # type: ignore[arg-type]


async def test_the_same_answer_in_a_scan_and_in_a_strategy(container: Container) -> None:
    """A strategy walks through one share bar by bar. A scan looks at all shares at one moment."""
    days = days_since(date(2021, 1, 4))
    shares = [await add_share(container, f"S{n}") for n in range(3)]
    lines = [walk(len(days), seed) for seed in range(3)]
    for share, line in zip(shares, lines, strict=True):
        await save(container, share, days, line)
    scan = await container.scanner.save(draft(shares), by=uuid4())
    engine = container.scanner.engine
    condition = await engine.prepare(scan.bound_condition)
    seen = set()
    for index in range(len(days) - 40, len(days), 4):
        moment = at(days[index], 18)
        result = await container.scanner.run(scan.id, as_of=moment)
        found = {answer.instrument_id: answer for answer in (*result.matches, *result.others)}
        for share, line in zip(shares, lines, strict=True):
            stored = np.array([float(str(round(price, 4))) for price in line[: index + 1]])
            time = np.array([at(day, 9, 30).timestamp() for day in days[: index + 1]])
            bars = Bars(time, stored, stored, stored, stored, np.full(index + 1, 1e6))
            (alone,) = await engine.answer(condition, [View(share, moment, bars, SOURCE, "raw")])
            assert found[share] == alone
            seen.add(alone.met)
    assert seen == {True, False}


async def test_ranking_problems_and_nothing_left_out(container: Container) -> None:
    days = days_since(date(2025, 6, 2))
    shares = {
        name: await add_share(container, name) for name in ("LOW", "HIGH", "MID", "DOWN", "NONE", "OLD")
    }
    levels = {"LOW": 30, "HIGH": 90, "MID": 60}
    for name, level in levels.items():
        await save(container, shares[name], days, np.linspace(level / 2, level, len(days)).tolist())
    await save(container, shares["DOWN"], days, np.linspace(90, 30, len(days)).tolist())
    await save(container, shares["OLD"], days[:-3], np.linspace(30, 90, len(days) - 3).tolist())
    contract = Instrument(
        uuid4(), Kind.FUTURE, "/ESH6", "CME", "USD", D(50), D("0.25"), at(date(2025, 1, 2), 9),
        expiry=date(2026, 3, 20),
    )  # fmt: skip
    await container.instruments.add(contract, {Source.IBKR: "1"})
    future, unknown = contract.id, uuid4()
    wanted = [*shares.values(), future, unknown]
    made = draft(wanted, rank_by=PriceValue("close"))
    scan = await container.scanner.save(made, by=uuid4())
    result = await container.scanner.run(scan.id, as_of=NOW)
    assert [a.instrument_id for a in result.matches] == [shares[n] for n in ("HIGH", "MID", "LOW")]
    assert [a.rank_value for a in result.matches] == [90, 60, 30]
    others = {a.instrument_id: a for a in result.others}
    assert set(others) == {shares["DOWN"], shares["NONE"], shares["OLD"], future, unknown}
    assert others[shares["DOWN"]].met is False
    for item in (shares["NONE"], shares["OLD"], future, unknown):
        assert others[item].met is None
        assert others[item].reason
    assert "old" in others[shares["OLD"]].reason
    assert result.unfinished == ()
    assert result.matches[0].bar_time == at(LAST, 9, 30)
    low = await container.scanner.save(draft(wanted, rank_by=made.rank_by, highest_first=False), by=uuid4())
    assert (low.version, scan.version) == (2, 1)
    result = await container.scanner.run(low.id, as_of=NOW)
    assert [a.rank_value for a in result.matches] == [30, 60, 90]


async def test_a_scan_in_the_past_sees_only_what_was_known(container: Container) -> None:
    share, days = await add_share(container), days_since(date(2025, 6, 2))
    await save(container, share, days, [*np.linspace(30, 60, len(days) - 1).tolist(), 10])
    scan = await container.scanner.save(
        draft([share], {"left": {"price": "close"}, "op": ">", "right": 20}), by=uuid4()
    )
    assert (await container.scanner.run(scan.id, as_of=NOW)).matches == ()
    during = await container.scanner.run(scan.id, as_of=at(LAST, 12))
    assert (during.matches[0].checks[0].left, during.matches[0].delayed) == (60, False)
    with pytest.raises(ScanError, match="future"):
        await container.scanner.run(scan.id, as_of=NOW + timedelta(minutes=1))


async def test_prices_before_a_split_are_not_mixed_in(container: Container) -> None:
    share, days = await add_share(container), days_since(date(2025, 10, 1))
    split = days[-10]
    await save(container, share, days, [100.0 if day < split else 50.0 for day in days])
    event = NewEvent(EventKind.SPLIT, share, at(split, 9, 30), None, at(split, 8), "sample", "2 for 1")
    await container.market_events.record(event, by=uuid4())

    async def average(period: int) -> float | None:
        data = {"left": {"indicator": "sma", "period": period}, "op": ">", "right": 0}
        scan = await container.scanner.save(draft([share], data), by=uuid4())
        result = await container.scanner.run(scan.id, as_of=NOW)
        (answer,) = (*result.matches, *result.others)
        return answer.checks[0].left

    assert await average(10) == 50
    assert await average(11) is None  # not 54.5


async def test_measures_of_the_analytics_can_be_used(container: Container) -> None:
    share, days = await add_share(container), days_since(date(2025, 6, 2))
    bench = await add_share(container, "BENCH", "etf")
    for item, seed in ((share, 1), (bench, 2)):
        await save(container, item, days, walk(len(days), seed))
    names = container.scanner.engine.measure_names
    assert {"implied_volatility", "build_up_calls", "ratio_interest", "rotation", "seasonality"} <= names
    volatility = {"left": {"measure": "historical_volatility"}, "op": ">", "right": 0.01}
    scan = await container.scanner.save(draft([share], volatility), by=uuid4())
    (match,) = (await container.scanner.run(scan.id, as_of=NOW)).matches
    report = await container.volatility.report(share, SOURCE, "raw", as_of=NOW)  # type: ignore[arg-type]
    assert match.checks[0].left == report.historical.value
    needs = {"rotation": {"benchmark": str(bench)}, "model": {"model": str(uuid4())}}
    for name in sorted(names):
        operand = {"measure": name} | needs.get(name, {})
        data = {"left": operand, "op": ">", "right": -1e9}
        scan = await container.scanner.save(draft([share], data), by=uuid4())
        result = await container.scanner.run(scan.id, as_of=NOW)
        (answer,) = (*result.matches, *result.others)
        assert answer.met is True or answer.reason, name


async def test_saving(container: Container) -> None:
    share, by = await add_share(container), uuid4()
    first = await container.scanner.save(draft([share]), by=by)
    assert (await container.scanner.save(draft([share]), by=by)).id == first.id  # sent twice
    second = await container.scanner.save(draft([share], values={"fast": 12}), by=by)
    assert (second.version, second.draft.values["fast"]) == (2, 12)
    assert (await container.scanner.get(first.id)).draft.values["fast"] == 10
    assert [s.id for s in await container.scanner.all()] == [second.id]
    assert '"version": "1"' in second.condition_text  # the version of the indicator is fixed
    for wrong in (
        {"instrument_ids": ()},
        {"instrument_ids": (share, share)},
        {"instrument_ids": tuple(uuid4() for _ in range(1001))},
        {"name": " "},
        {"prices": "none"},
        {"values": {"fast": 51}},
        {"space": Space(())},
        {"rank_by": Number(D(5))},
    ):
        with pytest.raises((ScanError, ConditionError, ValueError, Exception)) as problem:
            await container.scanner.save(draft([share], **wrong), by=by)
        assert hasattr(problem.value, "code"), wrong
    with pytest.raises(ScanError):
        await container.scanner.get(uuid4())


async def test_500_instruments_within_the_time_budget(container: Container) -> None:
    sessions = CALENDAR.sessions(at(date(2020, 1, 2), 0), at(LAST, 23))
    shares = [await add_share(container, f"T{n}") for n in range(500)]
    lines = {share: walk(len(sessions), seed) for seed, share in enumerate(shares)}
    await store_quickly(container, lines, sessions, SOURCE)
    condition = {
        "all": [
            *CROSS["all"],
            {"left": {"indicator": "rsi", "period": 14}, "op": "<", "right": 70},
            {"left": {"indicator": "adx", "period": 14}, "op": ">", "right": 20},
        ]
    }
    scan = await container.scanner.save(draft(shares, condition), by=uuid4())
    begin = perf_counter()
    result = await container.scanner.run(scan.id, as_of=NOW)
    seconds = perf_counter() - begin
    print(f"500 instruments, 4 conditions: {seconds:.1f} seconds. Budget: {TIME_BUDGET}.")
    assert result.unfinished == ()
    assert len(result.matches) + len(result.others) == 500
    assert 0 < len(result.matches) < 500
    assert not [a.reason for a in result.others if a.met is None]
    assert seconds < TIME_BUDGET.total_seconds()


async def test_what_is_not_finished_in_time_is_named(
    container: Container, caplog: pytest.LogCaptureFixture
) -> None:
    days = days_since(date(2025, 6, 2))
    shares = [await add_share(container, f"S{n}") for n in range(3)]
    for share in shares:
        await save(container, share, days, walk(len(days), 1))

    class Slow:
        names = container.scanner.engine.measure_names

        async def read(self, instrument_id: UUID, *_: object) -> dict[object, object]:
            if instrument_id != shares[0]:
                await asyncio.sleep(60)
            return {}

    real = container.scanner
    data = {"left": {"measure": "seasonality"}, "op": ">", "right": 0}
    scan = await real.save(draft(shares, data), by=uuid4())
    slow = ScannerService(
        container.database, container.clock, real.bars, container.indicators, Slow(),  # type: ignore[arg-type]
        budget=timedelta(seconds=1.5),
    )  # fmt: skip
    begin = perf_counter()
    result = await slow.run(scan.id, as_of=NOW)
    assert perf_counter() - begin < 3
    assert set(result.unfinished) == set(shares[1:])
    assert "1 of 3 instruments" in caplog.text
    assert [a.instrument_id for a in result.others] == [shares[0]]


async def test_the_routes(container: Container) -> None:
    share, days = await add_share(container), days_since(date(2025, 6, 2))
    await save(container, share, days, np.linspace(30, 60, len(days)).tolist())
    body = {
        "name": "Trend",
        "condition": {"left": {"indicator": "sma", "period": "$n"}, "op": ">", "right": 20.5},
        "rank_by": {"price": "close"},
        "instrument_ids": [str(share)],
        "source": SOURCE,
        "definitions": [{"name": "n", "type": "int", "default": 5, "min": 2, "max": 50, "step": 1}],
        "values": {"n": 7},
    }
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Tess", Role.TRADER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        reply = await client.post("/api/v1/scans", json=body)
        assert reply.status_code == 200, reply.text
        scan = reply.json()
        assert scan["version"] == 1
        assert (await client.get(f"/api/v1/scans/{scan['id']}")).json() == scan
        assert [item["id"] for item in (await client.get("/api/v1/scans")).json()] == [scan["id"]]
        reply = await client.post(f"/api/v1/scans/{scan['id']}/run")
        assert reply.status_code == 200, reply.text
        data = reply.json()
        assert datetime.fromisoformat(data["as_of"]) == NOW
        (match,) = data["matches"]
        assert (match["rank_value"], match["met"], match["delayed"]) == (60, True, False)
        assert match["checks"][0]["text"] == "sma(period=7) > 20.5"
        bad = body | {"condition": {"left": {"price": "x"}, "op": ">", "right": 1}}
        assert (await client.post("/api/v1/scans", json=bad)).status_code == 422
        assert (await client.post(f"/api/v1/scans/{uuid4()}/run")).status_code == 404
