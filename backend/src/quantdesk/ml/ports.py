"""What models need from others."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from quantdesk.features.models import FeatureRequest, FeatureTable, Leak
from quantdesk.ml.model_store import ModelState, SavedModel
from quantdesk.ml.models import ModelRun, Report, Wish
from quantdesk.ml.rl_env import Fee


class FeatureTables(Protocol):
    async def build(self, request: FeatureRequest, *, as_of: datetime) -> FeatureTable: ...
    async def check(self, request: FeatureRequest, *, as_of: datetime) -> list[Leak]: ...


class Fees(Protocol):
    async def of(self, instrument_id: UUID) -> Fee:
        """What the broker takes for one order of this instrument."""


class RunStore(Protocol):
    async def add(self, item: ModelRun, key: str) -> ModelRun:
        """The run that is saved, which can be an earlier one with the same key."""

    async def get(self, run_id: UUID) -> ModelRun | None: ...
    async def newest(self, limit: int) -> list[ModelRun]: ...
    async def wishes(self) -> list[Wish]:
        """All of them, whatever became of them."""

    async def claim(self, now: datetime, code_version: str) -> ModelRun | None: ...
    async def tell(self, run_id: UUID, progress: float, now: datetime) -> bool:
        """False if somebody stopped it."""

    async def finish(
        self,
        run_id: UUID,
        now: datetime,
        report: Report | None,
        problem: str,
        made: tuple[SavedModel, bytes] | None = None,
    ) -> None:
        """Saves the report and the model together, but nothing if somebody stopped the run."""

    async def stop(self, run_id: UUID, now: datetime) -> bool: ...


class ModelStore(Protocol):
    async def models(self) -> list[SavedModel]:
        """The newest one first."""

    async def model(self, model_id: UUID) -> SavedModel | None: ...
    async def numbers(self, model_id: UUID) -> bytes: ...
    async def leave(self, model_id: UUID, state: ModelState, reason: str, now: datetime) -> bool:
        """An active model gets another state. There is no way back."""
