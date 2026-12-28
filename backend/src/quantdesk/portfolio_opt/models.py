"""What money is divided between, and the plans that came out."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from quantdesk.performance.models import Metrics
from quantdesk.portfolio_opt.methods import Array, Method


class ItemKind(StrEnum):
    INSTRUMENT = "instrument"
    BACKTEST = "backtest"
    """The days of a finished backtest stand for its strategy."""


@dataclass(frozen=True, slots=True)
class Item:
    kind: ItemKind
    id: UUID


@dataclass(frozen=True, slots=True)
class Wish:
    items: tuple[Item, ...]
    start: date
    end: date
    methods: tuple[Method, ...] = tuple(Method)
    """Equal weight is always added."""
    total: float | None = None
    """How much of the money may be used. The owner's limits can only make it less."""
    cost_rate: float = 0.0005
    """Of all that is bought or sold: half the spread, size effect and fees (my choice)."""
    source: str = "alpaca"
    prices: str = "split"
    """Where the prices of instruments are from, and how they are adjusted."""


@dataclass(frozen=True, slots=True)
class Material:
    """The returns of the days that all items have."""

    names: tuple[str, ...]
    days: tuple[date, ...]
    table: Array
    data: Mapping[str, str]
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Line:
    method: Method
    weights: tuple[float, ...]
    """For the day after the last one, from all days."""
    cash: float
    risk_shares: tuple[float, ...]
    """Which part of the whole risk comes from each item."""
    past: Metrics
    """How this method would have done on days that it did not know, after costs."""
    turnover: float
    """All that was bought and sold in that time, in parts of the account."""
    costs: float
    """In parts of the money at the start."""
    chosen_on: tuple[date, ...]
    choices: tuple[tuple[float, ...], ...]


@dataclass(frozen=True, slots=True)
class Plan:
    id: UUID
    wish: Wish
    names: tuple[str, ...]
    each: float
    total: float
    """The limits that were used."""
    lines: tuple[Line, ...]
    """Equal weight is the first one."""
    data: Mapping[str, str]
    notes: tuple[str, ...]
    asked_by: UUID
    asked_at: datetime
