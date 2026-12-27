"""Saved models. A model is a list of plain numbers with a fingerprint. Reading one never runs any code."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from io import BytesIO
from uuid import UUID

import numpy as np

from quantdesk.ml.errors import BrokenModelError
from quantdesk.ml.models import Array, Method, Numbers, Wish

_FROM = "from"
RECENT = 120
"""How many days are compared with the learning time."""
_TIMES = 3
"""The limit is this many times the largest change between 120 learning days and all of them (my choice).

On made-up prices where nothing changes, up to 10 of 100 models are stopped in a year. If the moves double,
most are stopped, and if they become three times as large, nearly all.
"""
_STEP = 10
_GROUPS = 10
_LEAST_LIMIT = 0.25
_SMALLEST_SHARE = 0.001
"""All of these are my choices, except the limit."""


class ModelState(StrEnum):
    ACTIVE = "active"
    DRIFTED = "drifted"
    """The world is not the one it learned from. A new model has to learn."""
    RETIRED = "retired"
    """A person took it away. It does not come back."""


@dataclass(frozen=True, slots=True, eq=False)
class Piece:
    """What the model knew from one moment on. For older days, an older piece is used.

    So a test on past days sees only what the model could have known then.
    """

    known_from: datetime
    starts: tuple[Numbers, ...]
    """One for each seed. Their average answer is used."""


@dataclass(frozen=True, slots=True)
class Shape:
    """How the values of one feature were spread while the model learned."""

    name: str
    edges: tuple[float, ...]
    shares: tuple[float, ...]
    limit: float
    """More change than this stops the model."""

    def change(self, values: Array) -> float:
        """The population stability index of these values. 0 is no change."""
        now, before = _shares(np.array(self.edges), values), np.array(self.shares)
        now, before = np.maximum(now, _SMALLEST_SHARE), np.maximum(before, _SMALLEST_SHARE)
        return float(((now - before) * np.log(now / before)).sum())


@dataclass(frozen=True, slots=True)
class SavedModel:
    """It cannot be changed. Learning again makes another model with a higher number."""

    id: UUID
    run_id: UUID
    number: int
    method: Method
    wish: Wish
    learned_until: datetime
    """The last answer that it saw."""
    up_share: float
    shapes: tuple[Shape, ...]
    data: dict[str, str]
    """The fingerprint of the features of each instrument."""
    sha256: str
    code_version: str
    created_at: datetime
    state: ModelState = ModelState.ACTIVE
    reason: str = ""
    changed_at: datetime | None = None


def _shares(edges: Array, values: Array) -> Array:
    found: Array = np.bincount(np.searchsorted(edges, values, "right"), minlength=len(edges) + 1) / len(
        values
    )
    return found


def shapes_of(names: Sequence[str], x: Array, begins: Array) -> tuple[Shape, ...]:
    """One for each feature, from all rows of the learning time.

    The usual limit of 0.25 is only a rule of thumb without a proof: Yurdakul and Naranjo, "Statistical
    properties of the population stability index" (2020). So it is only the lowest limit here. The rest
    comes from how much the learning days themselves changed.
    """
    days = np.unique(begins)
    windows = [
        (begins >= days[first]) & (begins <= days[first + RECENT - 1])
        for first in range(0, len(days) - RECENT + 1, _STEP)
    ]
    found = []
    for name, values in zip(names, x.T, strict=True):
        edges = np.unique(np.quantile(values, np.linspace(0, 1, _GROUPS + 1)[1:-1]))
        whole = Shape(name, tuple(edges.tolist()), tuple(_shares(edges, values).tolist()), _LEAST_LIMIT)
        largest = max((whole.change(values[window]) for window in windows), default=0.0)
        found.append(replace(whole, limit=max(_LEAST_LIMIT, _TIMES * largest)))
    return tuple(found)


def pack(pieces: Sequence[Piece]) -> tuple[bytes, str]:
    """The bytes to save, and their fingerprint."""
    found = {_FROM: np.array([piece.known_from.timestamp() for piece in pieces])}
    for place, piece in enumerate(pieces):
        for seed, numbers in enumerate(piece.starts):
            found |= {f"{place}/{seed}/{name}": values for name, values in numbers.items()}
    if not all(np.isfinite(values).all() for values in found.values()):
        raise BrokenModelError("The model has a value that is not a number, so it was not saved.")
    file = BytesIO()
    np.savez_compressed(file, allow_pickle=False, **found)
    raw = file.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def unpack(raw: bytes, sha256: str) -> tuple[Piece, ...]:
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise BrokenModelError("The saved model was changed, so it is not used.")
    with np.load(BytesIO(raw), allow_pickle=False) as file:
        begins = file[_FROM]
        parts: list[dict[int, Numbers]] = [{} for _ in begins]
        for key in file.files:
            if key != _FROM:
                place, seed, name = key.split("/", 2)
                parts[int(place)].setdefault(int(seed), {})[name] = file[key]
    return tuple(
        Piece(datetime.fromtimestamp(float(begin), UTC), tuple(part[seed] for seed in sorted(part)))
        for begin, part in zip(begins, parts, strict=True)
    )


def piece_for(pieces: Sequence[Piece], as_of: datetime) -> Piece | None:
    """The newest one that existed then. None before the first one."""
    return next((piece for piece in reversed(pieces) if piece.known_from <= as_of), None)
