"""One share and one account, day after day. An agent says after each day whether to hold the share.

What it says after a day is done at the open of the next one, with the spread and the fees of the broker.
"""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import Array
from quantdesk.validation.splits import walk_forward

type Fee = Callable[[bool, float, float, date], float]
"""What the broker takes: whether it buys, how many shares, at which price, and on which day."""

CASH = 100_000.0
_INVESTED = 0.99
"""A little cash stays, so that the fees can be paid (my choice)."""
ACTIONS = (0, 1)
"""Nothing, or the share. No short sales and no borrowed money (my choice)."""


@dataclass(frozen=True, slots=True, eq=False)
class Track:
    """The days of one instrument."""

    x: Array
    """What is known after each day."""
    open: Array
    close: Array
    begins: Array
    """When each day was over, in seconds."""
    days: tuple[date, ...]

    def between(self, first: int, last: int) -> "Track":
        part = slice(first, last)
        return Track(self.x[part], self.open[part], self.close[part], self.begins[part], self.days[part])


@dataclass(frozen=True, slots=True)
class Deal:
    day: date
    is_buy: bool
    shares: int
    price: float
    fee: float


class TradingEnv:
    def __init__(self, track: Track, fee: Fee, *, cash: float = CASH, spread: float) -> None:
        if len(track.days) < 2:
            raise ModelInputError("An agent needs at least two days.")
        if min(track.open.min(), track.close.min()) <= 0:
            raise ModelInputError("Every price must be above zero.")
        self._track = track
        self._fee = fee
        self._start = cash
        self._half = spread / 2
        self._place = -1
        self._clear()

    def _clear(self) -> None:
        self.cash = self.equity = self._start
        self.shares = 0
        self.costs = 0.0
        self.deals: list[Deal] = []

    def reset(self) -> Array:
        self._place = 0
        self._clear()
        return self._state()

    def step(self, action: int) -> tuple[Array, float, bool]:
        """What is known after the next day, the return of that day, and whether it was the last one."""
        if self._place < 0:
            raise ModelInputError("The trading has not begun.")
        if self._place >= len(self._track.days) - 1:
            raise ModelInputError("The trading is over.")
        if action not in ACTIONS:
            raise ModelInputError("An action is 0 or 1.")
        self._place += 1
        if bool(self.shares) != bool(action):
            self._trade(is_buy=bool(action))
        before = self.equity
        self.equity = self.cash + self.shares * float(self._track.close[self._place])
        return self._state(), self.equity / before - 1, self._place == len(self._track.days) - 1

    def _trade(self, *, is_buy: bool) -> None:
        middle, day = float(self._track.open[self._place]), self._track.days[self._place]
        price = middle * (1 + self._half if is_buy else 1 - self._half)
        shares = int(self.cash * _INVESTED / price) if is_buy else self.shares
        if not shares:
            return
        fee = self._fee(is_buy, shares, price, day)
        change = shares if is_buy else -shares
        self.shares += change
        self.cash -= change * price + fee
        self.costs += shares * abs(price - middle) + fee
        self.deals.append(Deal(day, is_buy, shares, price, fee))

    def _state(self) -> Array:
        """The agent also has to know what it holds, because a change costs money."""
        return np.append(self._track.x[self._place], float(self.shares > 0))


def play(world: TradingEnv, actions: Iterable[int]) -> Array:
    """The return of each day for these actions."""
    world.reset()
    return np.array([world.step(action)[1] for action in actions])


def trading_folds(begins: Sequence[Array], parts: int) -> Iterator[tuple[float, float, float]]:
    """The last day to learn from, and the first and the last day of the test after it.

    The first decision of a test is made after the last learned day, so no day is left out.
    """
    days = np.unique(np.concatenate(begins))
    for split in walk_forward(len(days), parts, first=len(days) // 2):
        first = split.test[0]
        yield float(days[first - 1]), float(days[first]), float(days[split.test[-1]])


def random_actions(actions: Sequence[int], random: np.random.Generator) -> list[int]:
    """Decisions by luck, which hold the share about as long and change about as often as these."""
    line = np.array(actions)
    before, after = line[:-1], line[1:]
    leaves = [
        float((after[before == held] != held).mean()) if (before == held).any() else 0.0 for held in ACTIONS
    ]
    held = int(random.random() < line.mean())
    found = [held]
    for chance in random.random(len(line) - 1):
        if chance < leaves[held]:
            held = 1 - held
        found.append(held)
    return found
