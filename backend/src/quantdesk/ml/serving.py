"""The answers of saved models, for conditions of strategies and scans.

A model gives a number, and nothing else. It knows no orders, no accounts and no brokers. If anything is late,
broken, old or missing, there is no number, and a condition without a number opens nothing.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import numpy as np

from quantdesk.core.domain import TradingCalendar
from quantdesk.core.errors import ErrorCode
from quantdesk.features.models import FeatureTable
from quantdesk.ml.model_store import ModelState, Piece, SavedModel, piece_for, unpack
from quantdesk.ml.models import AGENTS, NETWORKS, WINDOW
from quantdesk.ml.ports import ModelStore
from quantdesk.ml.service import ModelParts, days_before, hold, say, wanted

LIMIT = timedelta(seconds=2)
"""An answer that takes longer comes too late (my choice)."""
_NOW = timedelta(minutes=5)
_WAIT = timedelta(seconds=30)
"""After a failure the next try is this much later."""
_KEEP = timedelta(minutes=10)
_MOST_KEPT = 100
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Answer:
    value: float | None
    """The chance that the answer is yes. For an agent, the part of its five starts that hold the share."""
    reason: str = ""
    """Why there is no value."""
    known_at: datetime | None = None
    source: str = ""


class ModelSignals:
    def __init__(
        self, parts: ModelParts, store: ModelStore, calendar: TradingCalendar, limit: timedelta = LIMIT
    ) -> None:
        self._parts = parts
        self._store = store
        self._calendar = calendar
        self._limit = limit
        self._answers: dict[tuple[UUID, UUID], tuple[datetime, Answer]] = {}
        self._failed: dict[tuple[UUID, UUID], tuple[datetime, Answer]] = {}
        self._tables: dict[tuple[UUID, UUID], tuple[datetime, FeatureTable]] = {}
        self._pieces: dict[UUID, tuple[Piece, ...]] = {}

    async def read(self, instrument_id: UUID, model_id: UUID, as_of: datetime) -> Answer:
        now, key = self._parts.clock.now(), (model_id, instrument_id)
        if now - as_of > _NOW:  # a test on past days has time, and there a failure must be seen
            return await self._answer(instrument_id, model_id, as_of, is_past=True)
        if key in self._failed and now - self._failed[key][0] < _WAIT:
            return self._failed[key][1]
        problem = ""
        try:
            async with asyncio.timeout(self._limit.total_seconds()):
                return await self._answer(instrument_id, model_id, as_of, is_past=False)
        except TimeoutError:
            problem = "The model did not answer in time."
        except Exception as error:  # whatever it is, a strategy must go on without this model
            _LOGGER.exception("model.failed", extra={"fields": {"model": str(model_id)}})
            problem = (
                getattr(error, "message", "") or "The model could not answer. The details are in the log."
            )
        fields = {"model": str(model_id), "instrument": str(instrument_id), "code": ErrorCode.MODEL_LATE}
        _LOGGER.warning("model.no_signal", extra={"fields": fields | {"problem": problem}})
        self._failed[key] = now, Answer(None, problem)
        return self._failed[key][1]

    async def _answer(self, instrument_id: UUID, model_id: UUID, as_of: datetime, *, is_past: bool) -> Answer:
        model = await self._store.model(model_id)
        if model is None:
            return Answer(None, "This model does not exist.")
        if model.state is not ModelState.ACTIVE:
            return Answer(None, f"Model {model.number} is not used any more: {model.reason}")
        if instrument_id not in model.wish.instrument_ids:
            return Answer(None, f"Model {model.number} did not learn from this instrument.")
        sessions = self._calendar.sessions(as_of - timedelta(days=10), as_of)
        ended = max(session.closes for session in sessions if session.closes <= as_of)
        key = model_id, instrument_id
        if not is_past and key in self._answers and self._answers[key][0] == ended:
            return self._answers[key][1]
        table = await self._table(model, instrument_id, as_of, is_past=is_past)
        rows = sum(moment <= as_of for moment in table.known_at)
        if not rows or table.known_at[rows - 1] < ended:
            return Answer(None, f"The prices of {ended:%Y-%m-%d} are not there yet.")
        if model_id not in self._pieces:
            self._pieces[model_id] = unpack(await self._store.numbers(model_id), model.sha256)
        known_at = table.known_at[rows - 1]
        piece = piece_for(self._pieces[model_id], known_at)
        if piece is None:
            return Answer(None, f"Model {model.number} knew nothing yet on this day.")
        value = await asyncio.to_thread(_value, model, piece, table, rows)
        if value is None:
            return Answer(None, "A feature is not known for this day.")
        found = Answer(value, "", known_at, f"model {model.number}")
        if not is_past:
            self._answers[key] = ended, found
        return found

    async def _table(
        self, model: SavedModel, instrument_id: UUID, as_of: datetime, *, is_past: bool
    ) -> FeatureTable:
        """For a test on past days it is made once. No feature uses a later day, which was checked before."""
        request = wanted(model.wish, instrument_id)
        if not is_past:
            return await self._parts.features.build(request, as_of=as_of)
        now, key = self._parts.clock.now(), (model.id, instrument_id)
        made = self._tables.get(key)
        if made is None or now - made[0] > _KEEP:
            if len(self._tables) >= _MOST_KEPT:
                self._tables.clear()
            made = self._tables[key] = now, await self._parts.features.build(request, as_of=now)
        return made[1]


def _value(model: SavedModel, piece: Piece, table: FeatureTable, rows: int) -> float | None:
    x = table.values[:rows]
    if model.method in AGENTS:
        begins = np.array([moment.timestamp() for moment in table.known_at[:rows]])
        good = np.isfinite(x).all(axis=1)
        held = hold(piece.starts, x[good & (begins >= piece.known_from.timestamp())])
        return float(np.mean([line[-1] for line in held])) if good[-1] else None
    window = days_before(x[-WINDOW:], WINDOW if model.method in NETWORKS else 1)[-1:]
    if not np.isfinite(window).all():
        return None
    return float(np.mean([say(model.method, numbers, window) for numbers in piece.starts]))
