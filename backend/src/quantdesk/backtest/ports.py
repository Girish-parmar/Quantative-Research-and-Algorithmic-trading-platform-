"""What a backtest needs from others. The research process joins it to risk, sizing and indicators."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

import numpy as np

from quantdesk.backtest.models import Asked, Past, Result, Setup
from quantdesk.brokers.ports import Brokers
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.domain import Quote
from quantdesk.costs.service import CostService
from quantdesk.execution.models import Turn
from quantdesk.instruments.models import Instrument
from quantdesk.orders.service import OrderService
from quantdesk.portfolio.service import BooksInMemory
from quantdesk.strategies.models import Action, Deployment, Ready

type Tell = Callable[[float], Awaitable[None]]
"""Hears how far a test is. An error that it raises stops the test."""
type Take = Callable[[], Awaitable[None]]
type Line = np.ndarray[tuple[int], np.dtype[np.float64]]


@dataclass(frozen=True, slots=True)
class Room:
    """One made-up account at one made-up time."""

    setup: Setup
    ready: Ready
    items: Mapping[UUID, Instrument]
    past: Past
    deployment: Deployment
    clock: SimulatedClock
    books: BooksInMemory
    brokers: Brokers
    shown: Mapping[UUID, Quote]
    """The price of this moment."""


class Loop(Protocol):
    async def cycle(self, account_id: UUID) -> list[Turn]: ...


@dataclass(frozen=True, slots=True)
class Machine:
    """The trading loop on this account."""

    loop: Loop
    orders: OrderService
    steps: Callable[[], Awaitable[list[Action]]]
    deployment: Callable[[], Deployment]


class Maker(Protocol):
    @property
    def costs(self) -> CostService: ...

    def machine(self, room: Room) -> Machine: ...

    async def bars_needed(self, ready: Ready) -> int:
        """Before the first day, so that every indicator has a value then."""

    async def signals(self, ready: Ready, past: Past, instrument_id: UUID) -> tuple[Line, Line]:
        """After every bar: whether the entry and the exit rule are true."""

    def share(self, ready: Ready) -> Decimal:
        """How much of the account one entry may use, for the fast version."""


class Versions(Protocol):
    async def ready(self, version_id: UUID, values: Mapping[str, object]) -> Ready: ...


class Guard(Protocol):
    """May refuse a test, for example because it would look at prices that are kept for the final one."""

    async def check(self, setup: Setup) -> None: ...


@dataclass(frozen=True, slots=True)
class Material:
    """The prices of a test, and what has to be said about them."""

    items: Mapping[UUID, Instrument]
    past: Past
    notes: tuple[str, ...]


class Library(Protocol):
    """Saved prices."""

    async def load(self, ready: Ready, start: date, end: date, bars_before: int) -> Material: ...


class Trials(Protocol):
    """Counts every attempt. Many attempts make a lucky one likely, so the count belongs to each result."""

    async def begin(self, setup: Setup, source_id: UUID) -> UUID:
        """Before the test, so that a test that never ends counts too."""

    async def end(self, trial_id: UUID, result: Result | None, problem: str) -> None: ...
    async def count(self, version_id: UUID) -> int:
        """Of its whole strategy, in all versions."""


class Store[W, R](Protocol):
    async def add(self, item: Asked[W, R], key: str) -> Asked[W, R]:
        """The same key of the same person gives the wish that is already there."""

    async def get(self, item_id: UUID) -> Asked[W, R] | None: ...
    async def newest(self, version_id: UUID | None, limit: int) -> list[Asked[W, R]]:
        """Without their results."""

    async def claim(self, now: datetime, code_version: str) -> Asked[W, R] | None:
        """The oldest one that waits, or one whose worker is gone. Nobody else gets it."""

    async def tell(self, item_id: UUID, progress: float, now: datetime) -> bool:
        """False if somebody stopped it."""

    async def finish(self, item_id: UUID, now: datetime, result: R | None, problem: str) -> None: ...
    async def stop(self, item_id: UUID, now: datetime) -> bool: ...
