from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from uuid import UUID

import pyarrow as pa
import pytest
from history_samples import END, SPY, START, clean
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.core.domain import Timeframe
from quantdesk.history.errors import ChangedFileError
from quantdesk.history.quality import DECIMALS
from quantdesk.history.store import HistoryStore, to_floats

WHERE = ("US", "etf", Timeframe.M5)


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    return HistoryStore(tmp_path)


def test_a_changed_raw_file_is_refused(store: HistoryStore, tmp_path: Path) -> None:
    saved = store.save_raw(b"time,open\n", "csv")
    assert store.read_raw(saved) == b"time,open\n"
    assert store.save_raw(b"time,open\n", "csv") == saved
    (tmp_path / saved.path).chmod(0o600)
    (tmp_path / saved.path).write_bytes(b"time,0pen\n")
    with pytest.raises(ChangedFileError):
        store.read_raw(saved)
    with pytest.raises(ChangedFileError):
        store.save_raw(b"time,open\n", "csv")
    (tmp_path / saved.path).unlink()
    with pytest.raises(ChangedFileError):
        store.read_raw(saved)


def test_bars_come_back_exactly_and_in_order(store: HistoryStore) -> None:
    bars = [bar.checked(SPY) for bar in clean()]
    files = store.save_bars(*WHERE, bars)
    assert all("market=US/type=etf/timeframe=5m/date=2024-01/" in file.path for file in files)
    assert store.read_bars([(1, file) for file in files], START, END, END) == bars


def test_the_same_bars_make_the_same_file(store: HistoryStore, tmp_path: Path) -> None:
    bars = [bar.checked(SPY) for bar in clean()]
    other = HistoryStore(tmp_path / "other")
    assert store.save_bars(*WHERE, bars) == other.save_bars(*WHERE, bars)


def test_a_changed_bar_file_is_refused(store: HistoryStore, tmp_path: Path) -> None:
    (file,) = store.save_bars(*WHERE, [bar.checked(SPY) for bar in clean()])
    path = tmp_path / file.path
    path.chmod(0o600)
    data = bytearray(path.read_bytes())
    data[200] ^= 1
    path.write_bytes(data)
    with pytest.raises(ChangedFileError):
        store.read_bars([(1, file)], START, END, END)


def test_nothing_is_read_before_it_was_known(store: HistoryStore) -> None:
    bars = [bar.checked(SPY) for bar in clean()]
    files = [(1, file) for file in store.save_bars(*WHERE, bars)]
    moment = bars[20].end
    assert store.read_bars(files, START, END, moment) == bars[:21]
    assert store.read_bars(files, START, END, moment - timedelta(microseconds=1)) == bars[:20]


def test_a_correction_replaces_only_its_own_bars(store: HistoryStore) -> None:
    first = [bar.checked(SPY) for bar in clean(seed=1)]
    better = [bar.checked(SPY) for bar in clean(seed=2)][5:8]
    files = [(1, f) for f in store.save_bars(*WHERE, first)] + [
        (2, f) for f in store.save_bars(*WHERE, better)
    ]
    assert store.read_bars(files, START, END, END) == [*first[:5], *better, *first[8:]]


def test_many_instruments_at_once_give_the_same_bars(store: HistoryStore) -> None:
    """Exactly the same floats as one by one, with corrections and with what was known then."""
    others = [UUID(int=number) for number in range(1, 5)]
    files, singles = [], {}
    for number, item in enumerate(others):
        bars = [bar.checked(item) for bar in clean(seed=number)]
        better = [bar.checked(item) for bar in clean(seed=number + 50)][5:8]
        own = [(1, f) for f in store.save_bars(*WHERE, bars)] + [
            (2, f) for f in store.save_bars(*WHERE, better)
        ]
        files += own
        singles[item] = own
    for moment in (END, bars[20].end):
        found = store.read_columns(files, START, END, moment)
        assert list(found) == others
        for item, columns in found.items():
            expected = store.read_bars(singles[item], START, END, moment)
            assert columns.start.tolist() == [bar.start.timestamp() for bar in expected]
            for name in ("open", "high", "low", "close", "volume"):
                assert getattr(columns, name).tolist() == [float(getattr(bar, name)) for bar in expected]
    assert store.read_columns([], START, END, END) == {}
    assert store.read_columns(files, START, END, START) == {}


@given(st.lists(st.decimals(min_value=0, max_value=D(10) ** 15, places=DECIMALS), min_size=1, max_size=50))
def test_every_decimal_becomes_the_nearest_float(values: list[D]) -> None:
    column = pa.chunked_array([pa.array(values, pa.decimal128(24, DECIMALS))])
    assert to_floats(column).tolist() == [float(value) for value in values]
