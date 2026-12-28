"""Searches in the database. Each of their attempts is also a line in the trials."""

from pydantic import TypeAdapter

from quantdesk.backtest.repository import JobQueue, JobRow
from quantdesk.core.database import Database
from quantdesk.optimize.models import Report, Wish


class OptimizationRow(JobRow):
    __tablename__ = "optimizations"


class SavedOptimizations(JobQueue[Wish, Report]):
    def __init__(self, database: Database) -> None:
        super().__init__(
            database, OptimizationRow, TypeAdapter(Wish), TypeAdapter(Report),
            lambda wish: wish.setup.version_id,
        )  # fmt: skip
