import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Timeframe, TradingCalendar
from quantdesk.core.errors import BrokerError, ErrorCode
from quantdesk.history.errors import HistoryError
from quantdesk.history.models import Adjustment, DownloadState, Fetched, Series
from quantdesk.history.providers.synthetic import synthetic_bars
from quantdesk.history.service import Downloads
from quantdesk.instruments.models import Kind, Source

START, END = datetime(2022, 1, 1, tzinfo=UTC), datetime(2024, 7, 1, tzinfo=UTC)
ANNA = uuid4()


@dataclass
class Sample:
    """A source with made-up prices. It remembers what was asked and can fail."""

    calendar: TradingCalendar
    asked: list[tuple[datetime, datetime]] = field(default_factory=list)
    problems: dict[int, Exception] = field(default_factory=dict)
    left_out: date | None = None
    wait: asyncio.Event | None = None
    adjustment = Adjustment.RAW
    symbols = Source.OWN

    def first_day(self, kind: Kind) -> date | None:
        return date(2024, 2, 1) if kind is Kind.OPTION else date(2016, 1, 1)

    def newest(self, now: datetime) -> datetime:
        return now - timedelta(minutes=16)

    async def fetch(
        self, symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched:
        self.asked.append((start, end))
        if problem := self.problems.pop(len(self.asked), None):
            raise problem
        if self.wait and len(self.asked) == 2:
            await self.wait.wait()
        sessions = self.calendar.sessions(start, end)
        bars = synthetic_bars(sessions, timeframe, seed=1, first_price=D(100), noise=D("0.001"))
        kept = tuple(bar for bar in bars if bar.start.date() != self.left_out)
        return Fetched(kept, ((f"{symbol} {start}".encode(), "txt"),))


@pytest.fixture
def source(container: Container) -> Sample:
    return Sample(container.calendar)


@pytest.fixture
def downloads(container: Container, source: Sample) -> Downloads:
    return Downloads(
        container.database, container.clock, container.instruments, container.history, {"sample": source}
    )


async def ask(downloads: Downloads, instrument_id: UUID, end: datetime = END, reason: str = "") -> UUID:
    job = await downloads.ask(
        "sample", instrument_id, Timeframe.D1, START, end, by=ANNA, accept_reason=reason
    )
    return job.id


async def test_a_stopped_download_resumes_where_it_stopped(
    container: Container, downloads: Downloads, source: Sample
) -> None:
    share = await add_share(container)
    job_id = await ask(downloads, share)
    source.wait = asyncio.Event()  # the second part hangs, and then the process is stopped
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(2):
            await downloads.run_next()
    (job,) = await downloads.recent()
    assert job.state is DownloadState.ACTIVE
    assert START < job.done_until < END
    done_until, source.wait = job.done_until, None
    await downloads.run_next()  # as a new process would do
    (job,) = await downloads.recent()
    assert (job.id, job.state, job.done_until) == (job_id, DownloadState.DONE, END)
    assert source.asked[2][0] == done_until  # the finished part is not asked again
    series = Series(share, Timeframe.D1, "sample", Adjustment.RAW)
    found = await container.history.bars(series, START, END, as_of=END)
    assert found.missing == 0
    assert (
        len({bar.start for bar in found.bars})
        == len(found.bars)
        == len(container.calendar.sessions(START, END))
    )
    assert await downloads.run_next() is False


async def test_missing_history_is_reported_and_not_filled(
    container: Container, downloads: Downloads, source: Sample
) -> None:
    share = await add_share(container)
    source.left_out = date(2023, 3, 1)
    await ask(downloads, share)
    await downloads.run_next()
    (job,) = await downloads.recent()
    assert (job.state, job.missing) == (DownloadState.DONE, 1)
    series = Series(share, Timeframe.D1, "sample", Adjustment.RAW)
    found = await container.history.bars(series, START, END, as_of=END)
    assert found.missing == 1
    assert date(2023, 3, 1) not in {bar.start.date() for bar in found.bars}


async def test_a_temporary_problem_keeps_the_download_waiting(
    container: Container, downloads: Downloads, source: Sample, clock: SimulatedClock
) -> None:
    await ask(downloads, await add_share(container))
    source.problems = {2: BrokerError("The source is not answering.", code=ErrorCode.BROKER_DOWN)}
    await downloads.run_next()
    (job,) = await downloads.recent()
    assert (job.state, job.problem) == (DownloadState.ACTIVE, "The source is not answering.")
    assert await downloads.run_next() is False  # not at once again
    clock.advance(timedelta(minutes=5))
    await downloads.run_next()
    (job,) = await downloads.recent()
    assert (job.state, job.problem) == (DownloadState.DONE, "")


async def test_a_refusal_ends_the_download_and_the_next_one_still_runs(
    container: Container, downloads: Downloads, source: Sample
) -> None:
    first = await ask(downloads, await add_share(container, "AAA"))
    second = await ask(downloads, await add_share(container, "BBB"))
    source.problems = {1: BrokerError("No permission.", code=ErrorCode.BROKER_REJECTED)}
    await downloads.run_next()
    await downloads.run_next()
    jobs = {job.id: job for job in await downloads.recent()}
    assert (jobs[first].state, jobs[first].problem) == (DownloadState.FAILED, "No permission.")
    assert jobs[second].state is DownloadState.DONE
    await downloads.resume(first)
    await downloads.run_next()
    assert {job.state for job in await downloads.recent()} == {DownloadState.DONE}


async def test_a_part_with_bad_prices_is_counted_and_the_rest_continues(
    container: Container, downloads: Downloads, source: Sample
) -> None:
    share = await add_share(container)
    fetch = source.fetch

    async def one_bad(
        symbol: str, kind: Kind, timeframe: Timeframe, start: datetime, end: datetime
    ) -> Fetched:
        good = await fetch(symbol, kind, timeframe, start, end)
        return Fetched((*good.bars, good.bars[-1]), good.originals) if len(source.asked) == 1 else good

    source.fetch = one_bad  # type: ignore[method-assign]
    await ask(downloads, share)
    await downloads.run_next()
    (job,) = await downloads.recent()
    assert (job.state, job.refused) == (DownloadState.DONE, 1)
    assert "duplicate" in job.problem


async def test_a_download_can_be_stopped_by_hand(container: Container, downloads: Downloads) -> None:
    job_id = await ask(downloads, await add_share(container))
    await downloads.stop(job_id)
    assert await downloads.run_next() is False
    await downloads.resume(job_id)
    assert await downloads.run_next() is True


async def test_what_cannot_be_downloaded_is_refused_at_once(
    container: Container, downloads: Downloads
) -> None:
    share, now = await add_share(container), container.clock.now()
    for start, end in ((datetime(2015, 1, 1, tzinfo=UTC), END), (START, now), (END, START)):
        with pytest.raises(HistoryError):
            await downloads.ask("sample", share, Timeframe.D1, start, end, by=ANNA)
    with pytest.raises(HistoryError):
        await downloads.ask("other", share, Timeframe.D1, START, END, by=ANNA)
    assert await downloads.recent() == []


async def test_downloads_through_the_web(container: Container) -> None:
    share = await add_share(container)
    body = {
        "source": "alpaca",
        "instrument_id": str(share),
        "timeframe": "1d",
        "start": START.isoformat(),
        "end": END.isoformat(),
    }
    async with browser(create_app(container)) as client:
        owner = (await container.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, owner))
        added = await client.post("/api/v1/data/downloads", json=body)
        assert added.status_code == 200, added.text
        job = added.json()
        assert job["state"] == "active"
        stopped = await client.post(f"/api/v1/data/downloads/{job['id']}/stop")
        assert stopped.json()["state"] == "stopped"
        assert [item["id"] for item in (await client.get("/api/v1/data/downloads")).json()] == [job["id"]]
        await client.post(f"/api/v1/data/downloads/{job['id']}/resume")
        await container.downloads.run_next()  # there are no keys yet
        (job,) = (await client.get("/api/v1/data/downloads")).json()
        assert job["state"] == "failed"
        assert "keys" in job["problem"]
        reply = await client.post("/api/v1/data/downloads", json=body | {"source": "nobody"})
        assert reply.status_code == 422
        reply = await client.post("/api/v1/data/downloads", json=body | {"source": "ibkr"})
        assert reply.status_code == 200, reply.text
        await container.downloads.run_next()
        found = (await client.get("/api/v1/data/downloads")).json()
        (other,) = [item for item in found if item["id"] == reply.json()["id"]]
        assert other["state"] == "failed"
        assert other["problem"]
        print(other["problem"])
