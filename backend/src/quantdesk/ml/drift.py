"""Warns when the inputs or the results of a model change. From then on the model gives no signal."""

import logging
from collections.abc import Sequence
from uuid import UUID

import numpy as np

from quantdesk.core.domain import Bar
from quantdesk.core.errors import AppError
from quantdesk.features.models import FeatureTable
from quantdesk.ml.labels import answers
from quantdesk.ml.model_store import RECENT, ModelState, Piece, SavedModel, unpack
from quantdesk.ml.models import AGENTS, NETWORKS, WINDOW, Array
from quantdesk.ml.ports import ModelStore
from quantdesk.ml.service import (
    SHARED,
    ModelParts,
    advantage,
    by_day,
    days_before,
    hold,
    losses,
    read_days,
    say,
    track_of,
    trade,
)  # fmt: skip

RESULT_DAYS = 120
FEWEST_DAYS = 40
"""Both are my choices."""
_LOGGER = logging.getLogger(__name__)

type _Read = Sequence[tuple[UUID, FeatureTable, tuple[Bar, ...]]]


class ModelWatch:
    def __init__(self, parts: ModelParts, store: ModelStore) -> None:
        self._parts = parts
        self._store = store

    async def look(self) -> list[SavedModel]:
        """The models that this look has stopped. A model that cannot be checked is named in the log."""
        stopped = []
        for model in await self._store.models():
            if model.state is not ModelState.ACTIVE:
                continue
            try:
                problem = await self._problem(model)
            except AppError as error:
                fields = {"model": str(model.id), "problem": error.message}
                _LOGGER.warning("model.not_checked", extra={"fields": fields})
                continue
            now = self._parts.clock.now()
            if problem and await self._store.leave(model.id, ModelState.DRIFTED, problem, now):
                stopped.append(await self._store.model(model.id) or model)
        return stopped

    async def _problem(self, model: SavedModel) -> str:
        now = self._parts.clock.now()
        read = [
            (key, *await read_days(self._parts, key, model.wish, now)) for key in model.wish.instrument_ids
        ]
        newest = np.concatenate([table.values[-RECENT:] for _, table, _ in read])
        for shape, column in zip(model.shapes, newest.T, strict=True):
            values = column[np.isfinite(column)]
            found = shape.change(values) if len(values) else 0.0
            if found > shape.limit:
                return (
                    f"The feature {shape.name} is not as it was while the model learned. "
                    f"The change is {found:.2f}, and the limit is {shape.limit:.2f}."
                )
        piece = unpack(await self._store.numbers(model.id), model.sha256)[-1]
        compare = _trading if model.method in AGENTS else _answering
        least = -float(self._parts.marks.min_t_statistic)
        for name, gains, shared in await compare(self._parts, model, piece, read):
            if len(gains) >= FEWEST_DAYS and advantage(gains, shared)[1] <= least:
                return f"In the last {len(gains)} days it was surely worse than {name}."
        return ""


type _Gains = list[tuple[str, Array, int]]
"""What it is compared with, how much better each day was, and how many neighbouring days say the same."""


async def _answering(parts: ModelParts, model: SavedModel, piece: Piece, read: _Read) -> _Gains:
    gains, begins = [], []
    window = WINDOW if model.method in NETWORKS else 1
    for _, table, bars in read:
        told = answers(bars, model.wish.label).value
        x = days_before(table.values, window)
        good = np.flatnonzero(np.isfinite(told) & np.isfinite(x).all(axis=(1, 2)))[-RESULT_DAYS:]
        if len(good):
            chance = np.mean([say(model.method, numbers, x[good]) for numbers in piece.starts], axis=0)
            dummy = np.full(len(good), model.up_share)
            gains.append(losses(dummy, told[good]) - losses(chance, told[good]))
            begins.append(np.array([table.known_at[place].timestamp() for place in good]))
    if not gains:
        return []
    return [("the dummy", by_day(np.concatenate(begins), np.concatenate(gains)), model.wish.label.bars)]


async def _trading(parts: ModelParts, model: SavedModel, piece: Piece, read: _Read) -> _Gains:
    tracks = [track_of(table, bars) for _, table, bars in read]
    tracks = [track.between(max(len(track.days) - RESULT_DAYS, 0), len(track.days)) for track in tracks]
    if any(len(track.days) < 2 for track in tracks):
        return []
    fees = [await parts.fees.of(key) for key, _, _ in read]
    lines = list(zip(*(hold(piece.starts, track.x[:-1]) for track in tracks), strict=True))
    agent = np.mean([trade(tracks, fees, model.wish.spread, line).days for line in lines], axis=0)
    holding = trade(tracks, fees, model.wish.spread, [[1] * (len(track.days) - 1) for track in tracks]).days
    return [("doing nothing", agent, SHARED), ("holding", agent - holding, SHARED)]
