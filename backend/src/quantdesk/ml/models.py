"""A wish for a model, what it learns from, and how good it was on days that it did not know."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

import numpy as np

from quantdesk.features.models import FeatureSpec
from quantdesk.ml.labels import LabelSpec

type Array = np.ndarray[tuple[int, ...], np.dtype[np.float64]]
type Places = np.ndarray[tuple[int, ...], np.dtype[np.intp]]
type Numbers = dict[str, Array]
"""A model that has learned. It is only numbers, so reading a saved one never runs any code."""


class Method(StrEnum):
    DUMMY = "dummy"
    """Knows only how often the answer was "up". A model that is not better than this is useless."""
    LOGISTIC = "logistic"
    FOREST = "forest"
    BOOSTING = "boosting"
    FORWARD = "forward"
    LSTM = "lstm"
    TRANSFORMER = "transformer"
    DQN = "dqn"
    PPO = "ppo"


CLASSIC = (Method.LOGISTIC, Method.FOREST, Method.BOOSTING)
NETWORKS = frozenset({Method.FORWARD, Method.LSTM, Method.TRANSFORMER})
AGENTS = frozenset({Method.DQN, Method.PPO})
"""They learn by trading. They do not answer a question, so they are compared by their returns."""
SEEDS = 5
"""A network depends on where it starts, so each one learns five times."""
WINDOW = 20
"""How many days a network sees (my choice)."""


class RunState(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Wish:
    """Daily bars only (my choice)."""

    instrument_ids: tuple[UUID, ...]
    start: date
    end: date
    features: tuple[FeatureSpec, ...]
    label: LabelSpec
    methods: tuple[Method, ...]
    """The dummy is always added. With a network the classic models are added too."""
    parts: int = 4
    """The later half of the days is divided into so many tests. Before each one the model learns again."""
    seed: int = 1
    source: str = "alpaca"
    prices: str = "split"
    spread: float = 0.0005
    """Only for agents: the difference between the buying and the selling price, as a part of the price."""


@dataclass(frozen=True, slots=True, eq=False)
class Samples:
    """One row for each instrument and day, in time order."""

    x: Array
    """Rows, days and features. The last day is the newest one. Classic models see only that."""
    y: Array
    begins: Array
    """When the features were known, in seconds."""
    ends: Array
    """When the answer was known."""
    items: Places
    """Which instrument."""


@dataclass(frozen=True, slots=True)
class Period:
    """One test, and what the models knew before it."""

    learned_until: datetime
    """The last answer that was learned."""
    first: datetime
    last: datetime
    train_rows: int
    test_rows: int


@dataclass(frozen=True, slots=True)
class Score:
    log_loss: float
    """How wrong the probabilities were. Smaller is better."""
    brier: float
    auc: float | None
    """0.5 is guessing and 1 is perfect. None if all answers were the same."""
    right: float
    """How often the likelier answer was the right one."""


@dataclass(frozen=True, slots=True)
class MethodLine:
    method: Method
    score: Score
    by_period: tuple[Score, ...]
    better: float | None
    """How much smaller the log loss is than that of the dummy, for an average day."""
    sureness: float | None
    """The same in standard errors. Days that share a part of their answer do not count twice."""
    passed: bool
    seeds: tuple[Score, ...] = ()
    """For a network: the score of each start. All of them are used together."""
    rival: Method | None = None
    """For a network: the best classic model. A network that is not better than this one is not used."""
    rival_sureness: float | None = None


@dataclass(frozen=True, slots=True)
class TradingLine:
    """One way to trade on the test days, after costs. Every instrument has the same money."""

    name: str
    total_return: float
    by_period: tuple[float, ...]
    trades: float
    """Purchases and sales. For five starts and for random trading it is the average."""
    costs: float
    """Fees and spread, as a part of the money at the start of a test, for all tests together."""
    held: float
    """On which part of the days it held something."""
    seeds: tuple[float, ...] = ()
    """The total return of each start."""
    against_nothing: float | None = None
    """How much better an average day was than doing nothing, in standard errors."""
    against_holding: float | None = None
    better_than_random: float | None = None
    """The part of the random runs that earned less."""
    passed: bool = False


@dataclass(frozen=True, slots=True)
class Report:
    lines: tuple[MethodLine, ...]
    """The dummy is the first one."""
    periods: tuple[Period, ...]
    best: Method | None
    """The best one that passed."""
    needed: float
    """The sureness that was needed. It grows with the number of attempts."""
    attempts: int
    """All different models that were tried on these instruments and days, also failed ones."""
    rows: int
    up_share: float
    names: tuple[str, ...]
    data: Mapping[str, str]
    notes: tuple[str, ...]
    trading: tuple[TradingLine, ...] = ()
    """Only for agents: nothing, holding, random trading, and then the agents."""


@dataclass(frozen=True, slots=True)
class ModelRun:
    id: UUID
    wish: Wish
    state: RunState
    progress: float
    problem: str
    code_version: str
    asked_by: UUID
    asked_at: datetime
    finished_at: datetime | None
    report: Report | None
