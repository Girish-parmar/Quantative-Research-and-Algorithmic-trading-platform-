"""Files on disk. The name of a file is the fingerprint of its content, so a change is always noticed."""

import os
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from quantdesk.core.domain import Bar, Timeframe
from quantdesk.history.errors import ChangedFileError
from quantdesk.history.models import Columns, StoredFile
from quantdesk.history.quality import DECIMALS

_NUMBER = pa.decimal128(24, DECIMALS)
_TIME = pa.timestamp("us", "UTC")
_SCHEMA = pa.schema(
    [
        ("instrument_id", pa.string()),
        *((name, _TIME) for name in ("start", "end", "available_at")),
        *((name, _NUMBER) for name in ("open", "high", "low", "close", "volume")),
    ]
)
_READ_ONLY = 0o400
_EXACT = 2**53
"""Up to here every whole number is an exact float."""

# Time limits come first. Otherwise a later correction could hide the bar that was known then.
_NEWEST = """
    SELECT * EXCLUDE (number) FROM bars
    WHERE available_at <= $as_of AND "start" >= $start AND "start" < $end
    QUALIFY row_number() OVER (PARTITION BY instrument_id, "start" ORDER BY number DESC) = 1
    ORDER BY instrument_id, "start"
"""


class HistoryStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def save_raw(self, data: bytes, ending: str) -> StoredFile:
        """Keep the original exactly as it arrived."""
        digest = sha256(data).hexdigest()
        return self._save(f"raw/{digest[:2]}/{digest}.{ending}", data)

    def read_raw(self, file: StoredFile) -> bytes:
        return self._read(file)

    def save_bars(
        self, market: str, kind: str, timeframe: Timeframe, bars: Sequence[Bar]
    ) -> list[StoredFile]:
        """One file for each month, or for each year of daily bars."""
        folder = f"bars/market={market}/type={kind}/timeframe={timeframe}"
        parts: dict[str, list[Bar]] = defaultdict(list)
        for bar in bars:
            parts[f"{bar.start:%Y}" if timeframe is Timeframe.D1 else f"{bar.start:%Y-%m}"].append(bar)
        return [self._save_part(f"{folder}/date={date}", parts[date]) for date in sorted(parts)]

    def _save_part(self, folder: str, bars: list[Bar]) -> StoredFile:
        rows = {name: [getattr(bar, name) for bar in bars] for name in _SCHEMA.names}
        rows["instrument_id"] = [str(value) for value in rows["instrument_id"]]
        sink = pa.BufferOutputStream()
        pq.write_table(pa.table(rows, schema=_SCHEMA), sink, compression="zstd")
        data = sink.getvalue().to_pybytes()
        return self._save(f"{folder}/{sha256(data).hexdigest()}.parquet", data)

    def read_bars(
        self, files: Sequence[tuple[int, StoredFile]], start: datetime, end: datetime, as_of: datetime
    ) -> list[Bar]:
        """Every file comes with its version number. The newest version of a bar wins."""
        table = self._newest(files, start, end, as_of)
        return [] if table is None else [_to_bar(row) for row in table.to_pylist()]

    def read_columns(
        self, files: Sequence[tuple[int, StoredFile]], start: datetime, end: datetime, as_of: datetime
    ) -> dict[UUID, Columns]:
        """The same bars as `read_bars`, for many instruments at once and without exact decimals."""
        table = self._newest(files, start, end, as_of)
        if table is None or not table.num_rows:
            return {}
        ids = table.column("instrument_id").combine_chunks().dictionary_encode()
        numbers = ids.indices.to_numpy()
        moments = table.column("start").cast(pa.int64()).to_numpy() / 1e6
        prices = [to_floats(table.column(name)) for name in Columns.__slots__[1:]]
        edges = [0, *(np.flatnonzero(np.diff(numbers)) + 1).tolist(), len(numbers)]
        names = ids.dictionary.to_pylist()
        return {
            UUID(names[numbers[first]]): Columns(*(line[first:last] for line in (moments, *prices)))
            for first, last in pairwise(edges)
        }

    def _newest(
        self, files: Sequence[tuple[int, StoredFile]], start: datetime, end: datetime, as_of: datetime
    ) -> pa.Table | None:
        tables = []
        for number, file in files:
            table = pq.ParquetFile(pa.BufferReader(self._read(file))).read(use_threads=False)
            tables.append(table.append_column("number", pa.array([number] * table.num_rows, pa.int64())))
        if not tables:
            return None
        with duckdb.connect(config={"enable_external_access": "false"}) as query:
            query.execute("SET TimeZone = 'UTC'")
            query.register("bars", pa.concat_tables(tables))
            limits = {"as_of": as_of, "start": start, "end": end}
            return query.sql(_NEWEST, params=limits).to_arrow_table()

    def _save(self, name: str, data: bytes) -> StoredFile:
        path = self._root / name
        file = StoredFile(name, sha256(data).hexdigest(), len(data))
        if path.exists():
            self._read(file)
            return file
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_name(f"{uuid4()}.part")
        with unfinished.open("wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        unfinished.chmod(_READ_ONLY)
        unfinished.replace(path)  # appears complete or not at all
        return file

    def _read(self, file: StoredFile) -> bytes:
        try:
            data = (self._root / file.path).read_bytes()
        except FileNotFoundError:
            raise ChangedFileError(
                "A saved data file is missing.", action="Download this data again."
            ) from None
        if sha256(data).hexdigest() != file.sha256:
            raise ChangedFileError(
                "A saved data file was changed.", action="Do not use old results. Download this data again."
            )
        return data


def to_floats(column: pa.ChunkedArray) -> np.ndarray[Any, np.dtype[np.float64]]:
    """The nearest float of every decimal, as `float(value)` gives it. Arrow's own cast can miss it."""
    values = column.cast(_NUMBER).combine_chunks()
    words = np.frombuffer(values.buffers()[1], dtype="<i8").reshape(-1, 2)
    low, high = words[values.offset : values.offset + len(values)].T
    scale = 10**DECIMALS
    whole = low % scale == 0
    # One division of two exact numbers rounds once, so the result is right.
    result: np.ndarray[Any, np.dtype[np.float64]] = np.where(whole, low // scale, low / scale)
    exact = (high == 0) & (low >= 0) & ((low < _EXACT) | (whole & (low // scale < _EXACT)))
    for index in np.flatnonzero(~exact).tolist():
        result[index] = float(values[index].as_py())
    return result


def _to_bar(row: dict[str, object]) -> Bar:
    values = dict(row)
    for name in ("start", "end", "available_at"):
        moment = values[name]
        assert isinstance(moment, datetime)  # noqa: S101 - the file format says so
        values[name] = moment.astimezone(UTC)
    values["instrument_id"] = UUID(str(row["instrument_id"]))
    return Bar(**values)  # type: ignore[arg-type]
