import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

import pytest
from integration_helpers import browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Timeframe
from quantdesk.history.errors import BadDataError, ChangedFileError, NoHistoryError
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.history.providers.synthetic import synthetic_bars
from quantdesk.instruments.models import Instrument, Kind

START, END = datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 2, 1, tzinfo=UTC)
ANNA = uuid4()


@pytest.fixture
async def series(container: Container) -> Series:
    spy = Instrument(
        uuid4(), Kind.ETF, "SPY", "ARCA", "USD", D(1), D("0.01"), datetime(2000, 1, 3, tzinfo=UTC)
    )
    await container.instruments.add(spy, {})
    return Series(spy.id, Timeframe.D1, "sample", Adjustment.RAW)


def bars(container: Container, seed: int = 1) -> list[RawBar]:
    return synthetic_bars(
        container.calendar.sessions(START, END), Timeframe.D1, seed=seed, first_price=D(100)
    )


def incoming(series: Series, rows: list[RawBar]) -> Incoming:
    return Incoming(series, START, END, tuple(rows), ((b"original file", "csv"),))


async def test_results_are_the_same_on_every_run_and_old_versions_stay(
    container: Container, series: Series
) -> None:
    history = container.history
    first = await history.save(incoming(series, bars(container)), by=ANNA)
    before = await history.bars(series, START, END, as_of=END)
    assert before == await history.bars(series, START, END, as_of=END)
    assert len(before.bars) == 21  # trading days in January 2024
    assert (before.version, before.missing) == (first.id, 0)
    await history.save(incoming(series, bars(container, seed=2)), by=ANNA)
    after = await history.bars(series, START, END, as_of=END)
    assert after.data_hash != before.data_hash
    assert await history.bars(series, START, END, as_of=END, version=first.id) == before


async def test_bad_data_is_refused_recorded_and_never_served(container: Container, series: Series) -> None:
    rows = bars(container)
    rows[3] = replace(rows[3], high=D(1))
    with pytest.raises(BadDataError, match="impossible"):
        await container.history.save(incoming(series, rows), by=ANNA)
    with pytest.raises(BadDataError):
        await container.history.save(incoming(series, rows), by=ANNA, accept_reason="I want it anyway")
    batches = await container.history.batches(series.instrument_id)
    assert [batch.accepted for batch in batches] == [False, False]
    with pytest.raises(NoHistoryError):
        await container.history.bars(series, START, END, as_of=END)


async def test_refused_data_does_not_become_the_newest_version(container: Container, series: Series) -> None:
    good = await container.history.save(incoming(series, bars(container)), by=ANNA)
    rows = bars(container, seed=2)
    rows[3] = replace(rows[3], high=D(1))
    with pytest.raises(BadDataError):
        await container.history.save(incoming(series, rows), by=ANNA)
    assert (await container.history.bars(series, START, END, as_of=END)).version == good.id


async def test_a_suspicious_jump_needs_a_reason(container: Container, series: Series) -> None:
    rows = bars(container)
    names = ("open", "high", "low", "close")
    rows[10:] = [
        replace(r, **{n: (getattr(r, n) / 10).quantize(D("0.01")) for n in names}) for r in rows[10:]
    ]
    with pytest.raises(BadDataError, match="jump"):
        await container.history.save(incoming(series, rows), by=ANNA)
    batch = await container.history.save(incoming(series, rows), by=ANNA, accept_reason="Real 10 for 1 split")
    assert batch.accept_reason == "Real 10 for 1 split"


async def test_missing_days_are_reported_with_the_bars(container: Container, series: Series) -> None:
    rows = bars(container)
    await container.history.save(incoming(series, rows[:5] + rows[7:]), by=ANNA)
    found = await container.history.bars(series, START, END, as_of=END)
    assert found.missing == 2
    assert len(found.bars) == 19


async def test_a_changed_file_on_disk_stops_the_read(container: Container, series: Series) -> None:
    await container.history.save(incoming(series, bars(container)), by=ANNA)
    folder: Path = container.settings.history.directory
    file = next(folder.rglob("*.parquet"))
    file.chmod(0o600)
    file.write_bytes(file.read_bytes() + b"x")
    with pytest.raises(ChangedFileError):
        await container.history.bars(series, START, END, as_of=END)


async def test_sources_are_never_mixed(container: Container, series: Series) -> None:
    await container.history.save(incoming(series, bars(container)), by=ANNA)
    for other in (replace(series, source="other"), replace(series, adjustment=Adjustment.SPLIT)):
        with pytest.raises(NoHistoryError):
            await container.history.bars(other, START, END, as_of=END)


async def test_the_app_cannot_change_a_batch(container: Container) -> None:
    for command in ("update history_batches set accepted = true", "delete from history_files"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(command))


async def test_a_file_can_be_added_and_read_through_the_web(container: Container, series: Series) -> None:
    rows = bars(container)[:3]
    lines = [f"{r.start:%Y-%m-%d},{r.open},{r.high},{r.low},{r.close},{r.volume}" for r in rows]
    body = {
        "instrument_id": str(series.instrument_id),
        "timeframe": "1d",
        "start": "2024-01-02T00:00:00Z",
        "end": "2024-01-05T00:00:00Z",
        "time_zone": "America/New_York",
        "text": "\n".join(["date,open,high,low,close,volume", *lines]),
    }
    async with browser(create_app(container)) as client:
        owner = (await container.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, owner))
        added = await client.post("/api/v1/data/files", json=body)
        assert added.status_code == 200, added.text
        query = {k: body[k] for k in ("instrument_id", "timeframe", "start", "end")} | {"source": "file"}
        reply = (await client.get("/api/v1/data/bars", params=query)).json()
        assert [bar["close"] for bar in reply["bars"]] == [str(r.close) for r in rows]
        assert reply["source"] == "file"
        broken = body | {"text": str(body["text"]).replace(str(rows[0].high), "0.01")}
        refused = await client.post("/api/v1/data/files", json=broken)
        assert refused.status_code == 422
        assert refused.json()["code"] == "DATA_BAD_PRICE"
        found = (
            await client.get("/api/v1/data/batches", params={"instrument_id": body["instrument_id"]})
        ).json()
        assert json.dumps(found[0]["findings"]).count("impossible") == 1
