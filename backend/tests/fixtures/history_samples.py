"""Clean sample data that the tests then damage in one way at a time."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal as D
from uuid import UUID, uuid4

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Session, Timeframe
from quantdesk.history.models import Adjustment, Batch, Finding, RawBar, Series
from quantdesk.history.providers.synthetic import synthetic_bars
from quantdesk.history.quality import DECIMALS
from quantdesk.history.repository import HistoryRepository
from quantdesk.history.store import _SCHEMA, HistoryStore
from quantdesk.market_events.providers.us import UsCalendar

SPY = UUID(int=1)
START, END = datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 13, tzinfo=UTC)
NOW = datetime(2024, 2, 1, tzinfo=UTC)
CALENDAR = UsCalendar()


def clean(timeframe: Timeframe = Timeframe.M5, seed: int = 7) -> list[RawBar]:
    return synthetic_bars(CALENDAR.sessions(START, END), timeframe, seed=seed, first_price=D("470.25"))


def names(findings: Iterable[Finding]) -> set[str]:
    return {finding.check for finding in findings}


async def store_quickly(
    container: Container, lines: Mapping[UUID, Sequence[float]], sessions: Sequence[Session], source: str
) -> None:
    """Many clean daily bars, straight into the store: one file for each year, as a real download makes."""
    starts = np.array([session.opens for session in sessions], dtype=object)
    ends = np.array([session.closes for session in sessions], dtype=object)
    years = np.array([session.opens.year for session in sessions])
    now = container.clock.now()
    store = HistoryStore(container.settings.history.directory)
    async with container.database.transaction() as session:
        for share, line in lines.items():
            prices, files = np.round(np.array(line), 4), []
            for year in np.unique(years):
                inside = years == year
                price = pa.array(prices[inside]).cast(pa.decimal128(24, DECIMALS), safe=False)
                table = {
                    "instrument_id": [str(share)] * int(inside.sum()),
                    "start": list(starts[inside]),
                    "end": list(ends[inside]),
                    "available_at": list(ends[inside]),
                    **dict.fromkeys(("open", "high", "low", "close"), price),
                    "volume": [D(1_000_000)] * int(inside.sum()),
                }
                sink = pa.BufferOutputStream()
                pq.write_table(pa.table(table, schema=_SCHEMA), sink, compression="zstd")
                files.append(store._save(f"bars/{share}/{year}.parquet", sink.getvalue().to_pybytes()))
            series = Series(share, Timeframe.D1, source, Adjustment.RAW)
            batch = Batch(
                uuid4(), series, sessions[0].opens, sessions[-1].closes, True, "", (), len(line), now
            )
            await HistoryRepository(session).add(batch, None, [], files)
