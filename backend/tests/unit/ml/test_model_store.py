"""A saved model is a list of numbers with a fingerprint."""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest

from quantdesk.ml.errors import BrokenModelError
from quantdesk.ml.model_store import RECENT, Piece, pack, piece_for, shapes_of, unpack

DAY = datetime(2026, 3, 2, 21, tzinfo=UTC)


def pieces() -> list[Piece]:
    return [
        Piece(DAY + timedelta(days=30 * number), ({"a": np.full((2, 3), number + 0.1)}, {"a": np.zeros(1)}))
        for number in range(12)
    ]


def test_what_was_saved_comes_back() -> None:
    raw, sha256 = pack(pieces())
    found = unpack(raw, sha256)
    assert [piece.known_from for piece in found] == [piece.known_from for piece in pieces()]
    for one, other in zip(found, pieces(), strict=True):
        assert [set(start) for start in one.starts] == [{"a"}, {"a"}]
        assert (one.starts[0]["a"] == other.starts[0]["a"]).all()


def test_a_changed_model_is_refused() -> None:
    raw, sha256 = pack(pieces())
    for place in (0, len(raw) // 2, len(raw) - 1):
        changed = bytearray(raw)
        changed[place] ^= 1
        with pytest.raises(BrokenModelError, match="was changed"):
            unpack(bytes(changed), sha256)


def test_a_program_inside_a_model_is_never_run() -> None:
    class Trap:
        def __reduce__(self) -> tuple[object, tuple[str]]:
            return pytest.fail, ("the program inside was run",)

    file = io.BytesIO()
    parts: Any = {"from": np.array([0.0]), "0/0/a": np.array([Trap()], dtype=object)}
    np.savez(file, **parts)
    raw = file.getvalue()
    with pytest.raises(ValueError, match="allow_pickle=False"):
        unpack(raw, hashlib.sha256(raw).hexdigest())


def test_what_is_no_number_is_not_saved() -> None:
    with pytest.raises(BrokenModelError, match="not a number"):
        pack([Piece(DAY, ({"a": np.array([np.nan])},))])


def test_each_day_gets_what_was_known_then() -> None:
    line = pieces()
    assert piece_for(line, DAY - timedelta(seconds=1)) is None
    assert piece_for(line, DAY) is line[0]
    assert piece_for(line, DAY + timedelta(days=59)) is line[1]
    assert piece_for(line, DAY + timedelta(days=9999)) is line[-1]


def test_the_shape_of_the_learning_time() -> None:
    random = np.random.default_rng(1)
    begins = np.repeat(np.arange(500, dtype=np.float64), 2)
    calm, slow = random.normal(0, 1, 1000), np.sin(begins / 60) + random.normal(0, 0.1, 1000)
    same = np.ones(1000)
    one, two, three = shapes_of(("calm", "slow", "same"), np.stack([calm, slow, same], axis=1), begins)
    assert one.change(calm) == pytest.approx(0)
    assert sum(one.shares) == pytest.approx(1)
    assert one.change(random.normal(0, 1, 2 * RECENT)) < one.limit
    assert one.change(random.normal(1, 1, 2 * RECENT)) > one.limit
    windows = [slow[2 * first : 2 * (first + RECENT)] for first in range(0, 500 - RECENT + 1, 10)]
    assert two.limit == pytest.approx(3 * max(two.change(window) for window in windows))
    assert two.limit > 1  # it wandered while the model learned, so it may do that later too
    assert three.change(np.ones(100)) == 0
    assert three.change(np.zeros(100)) > three.limit
