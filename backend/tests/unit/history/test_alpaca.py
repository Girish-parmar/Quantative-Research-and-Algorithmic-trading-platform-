"""The replies are written in the format of Alpaca's own documentation. No network is used."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest
from history_samples import CALENDAR

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment
from quantdesk.history.providers.alpaca import AlpacaHistory
from quantdesk.instruments.models import Kind

PAGES = [Path(__file__).parents[2] / f"fixtures/alpaca_page_{number}.json" for number in (1, 2)]
START, END = datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 3, tzinfo=UTC)
KEY = "PK-not-a-real-key"

type Handler = Callable[[httpx.Request], httpx.Response]


class Desk:
    """A provider with a clock that jumps instead of waiting."""

    def __init__(self, handler: Handler) -> None:
        self.clock = SimulatedClock(datetime(2024, 6, 3, 15, tzinfo=UTC))
        self.requests: list[tuple[datetime, httpx.Request]] = []
        self.waits: list[float] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append((self.clock.now(), request))
            return handler(request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(record))
        self.provider = AlpacaHistory(client, self.keys, CALENDAR, self.clock, self.sleep)

    async def keys(self) -> tuple[str, str]:
        return KEY, "not-a-real-secret"

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))


def two_pages(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PAGES["page_token" in request.url.params].read_bytes())


async def test_recorded_pages_become_exact_bars() -> None:
    desk = Desk(two_pages)
    fetched = await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)
    assert [f"{bar.start:%H:%M}-{bar.end:%H:%M}" for bar in fetched.bars] == [
        "14:30-14:35",
        "14:35-14:40",
        "14:45-14:50",
    ]  # before the open and after the close are left out, and the missing bar is not invented
    assert fetched.bars[2].close == D("472.3125")
    assert fetched.bars[1].volume == D("960937.5")
    assert [data for data, _ in fetched.originals] == [page.read_bytes() for page in PAGES]


async def test_the_request_asks_for_raw_prices_and_never_the_end_itself() -> None:
    desk = Desk(two_pages)
    await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)
    first, second = (request for _, request in desk.requests)
    assert (first.url.host, first.url.path) == ("data.alpaca.markets", "/v2/stocks/bars")
    asked = dict(first.url.params)
    assert asked["adjustment"] == "raw"
    assert asked["asof"] == "2024-01-03"
    assert datetime.fromisoformat(asked["end"]) < END  # Alpaca includes the end
    assert second.url.params["page_token"] == json.loads(PAGES[0].read_text())["next_page_token"]
    assert first.headers["APCA-API-KEY-ID"] == KEY
    assert KEY not in str(first.url)
    assert desk.provider.adjustment is Adjustment.RAW


async def test_a_day_bar_gets_the_hours_of_its_trading_day() -> None:
    reply = {"bars": {"SPY": [{"c": 1, "h": 1, "l": 1, "o": 1, "t": "2024-07-03T04:00:00Z", "v": 1}]}}
    desk = Desk(lambda _: httpx.Response(200, json=reply | {"next_page_token": None}))
    period = datetime(2024, 7, 1, tzinfo=UTC), datetime(2024, 7, 6, tzinfo=UTC)
    (bar,) = (await desk.provider.fetch("SPY", Kind.ETF, Timeframe.D1, *period)).bars
    assert (bar.start, bar.end) == (
        period[0].replace(day=3, hour=13, minute=30),
        period[0].replace(day=3, hour=17),
    )


async def test_options_use_their_own_address_and_have_a_first_day() -> None:
    desk = Desk(lambda _: httpx.Response(200, json={"bars": {}, "next_page_token": None}))
    name = "AAPL240419P00140000"
    fetched = await desk.provider.fetch(
        name, Kind.OPTION, Timeframe.D1, datetime(2024, 3, 1, tzinfo=UTC), END
    )
    assert fetched.bars == ()
    asked = desk.requests[0][1].url
    assert asked.path == "/v1beta1/options/bars"
    assert not {"adjustment", "feed", "asof"} & set(asked.params)
    assert desk.provider.first_day(Kind.OPTION) == date(2024, 2, 1)
    assert desk.provider.first_day(Kind.SHARE) == date(2016, 1, 1)


async def test_the_minute_limit_is_respected() -> None:
    desk = Desk(lambda _: httpx.Response(200, json={"bars": {}, "next_page_token": None}))
    for _ in range(450):
        await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)
    times = [when for when, _ in desk.requests]
    minute = timedelta(seconds=60)
    assert max(sum(start <= t < start + minute for t in times) for start in times) <= 200
    assert times[-1] - times[0] >= 2 * minute


async def test_a_refusal_for_too_many_calls_waits_as_long_as_asked() -> None:
    replies = iter([429, 200])

    def answer(_: httpx.Request) -> httpx.Response:
        reset = str(int(desk.clock.now().timestamp()) + 17)
        body: dict[str, object] = {"bars": {}, "next_page_token": None}
        return httpx.Response(next(replies), json=body, headers={"X-RateLimit-Reset": reset})

    desk = Desk(answer)
    await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)
    assert desk.waits == [17]


@pytest.mark.parametrize(
    ("reply", "code", "calls"),
    [
        (httpx.Response(401, json={"message": "forbidden"}), ErrorCode.BROKER_LOGIN_NEEDED, 1),
        (httpx.Response(403, json={"message": "subscription"}), ErrorCode.BROKER_LOGIN_NEEDED, 1),
        (httpx.Response(400, json={"message": "invalid symbol"}), ErrorCode.BROKER_REJECTED, 1),
        (httpx.Response(500), ErrorCode.BROKER_DOWN, 5),
        (httpx.Response(200, text="<html>busy</html>"), ErrorCode.BROKER_DOWN, 5),
        (httpx.Response(200, json={"bars": {}}), ErrorCode.BROKER_DOWN, 5),
        (httpx.Response(200, json={"bars": {"QQQ": []}, "next_page_token": None}), ErrorCode.BROKER_DOWN, 5),
        (httpx.Response(200, json={"bars": {}, "next_page_token": "again"}), ErrorCode.BROKER_DOWN, 2),
    ],
)
async def test_every_bad_answer_is_an_error_and_never_an_empty_period(
    reply: httpx.Response, code: ErrorCode, calls: int
) -> None:
    desk = Desk(lambda _: httpx.Response(reply.status_code, content=reply.content))
    with pytest.raises(AppError) as error:
        await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)
    assert error.value.code is code
    assert KEY not in str(error.value)
    assert len(desk.requests) == calls


async def test_a_lost_connection_is_tried_again() -> None:
    answers = iter([httpx.ConnectError("gone"), None])

    def answer(request: httpx.Request) -> httpx.Response:
        if problem := next(answers, None):
            raise problem
        return two_pages(request)

    desk = Desk(answer)
    assert len((await desk.provider.fetch("SPY", Kind.ETF, Timeframe.M5, START, END)).bars) == 3


async def test_the_latest_minutes_and_hour_bars_are_refused() -> None:
    desk = Desk(two_pages)
    assert desk.provider.newest(desk.clock.now()) <= desk.clock.now() - timedelta(minutes=15)
    with pytest.raises(HistoryError):
        await desk.provider.fetch("SPY", Kind.ETF, Timeframe.H1, START, END)
    assert desk.requests == []
