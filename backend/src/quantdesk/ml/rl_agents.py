"""Two agents that learn by trading in the world of `rl_env`. Only this file and `neural` load PyTorch.

Sources: Mnih and others, "Human-level control through deep reinforcement learning" (2015); van Hasselt and
others, "Deep Reinforcement Learning with Double Q-learning" (2016); Schulman and others, "Proximal Policy
Optimization Algorithms" (2017).
"""

from collections.abc import Sequence
from copy import deepcopy
from itertools import cycle
from typing import Any

import numpy as np
import numpy.typing as npt
import torch
from torch import Tensor, nn

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import Array, Method, Numbers
from quantdesk.ml.rl_env import ACTIONS, Fee, Track, TradingEnv

_WIDTH = 32
_STEPS = 12_000
_LATER = 0.9
"""How much the next day counts. A deal has to pay within about ten days."""
_SCALE = 100.0
"""Returns are learned in percent, because very small numbers teach slowly."""
_LEARNING_RATE = 1e-3
_MEMORY = 10_000
_BATCH = 64
_LEARN_EVERY = 4
_FOLLOW = 0.02
_ROLLOUT = 600
_PASSES = 6
_CLIP = 0.2
_SMOOTH = 0.95
_CURIOUS = 0.01
"""Usual numbers from the papers, made smaller for few days (my choices)."""


def _net(features: int, out: int) -> nn.Sequential:
    return nn.Sequential(
        nn.Linear(features, _WIDTH), nn.Tanh(), nn.Linear(_WIDTH, _WIDTH), nn.Tanh(), nn.Linear(_WIDTH, out)
    )


def _tensor(values: npt.NDArray[np.floating[Any]]) -> Tensor:
    return torch.from_numpy(np.asarray(values, dtype=np.float32))


def _scaled(x: Array, middle: Array, spread: Array) -> Array:
    found: Array = np.clip((x - middle) / spread, -10, 10)
    return found


class _Worlds:
    """One instrument after the other, again and again."""

    def __init__(self, tracks: Sequence[Track], fees: Sequence[Fee], spread: float) -> None:
        worlds = [TradingEnv(track, fee, spread=spread) for track, fee in zip(tracks, fees, strict=True)]
        self._all = cycle(worlds)
        self._now = next(self._all)
        self.state = self._now.reset()

    def step(self, action: int) -> tuple[Array, float, bool]:
        """What came after it. If that was the last day, the next instrument begins."""
        after, gain, is_over = self._now.step(action)
        self.state = after
        if is_over:
            self._now = next(self._all)
            self.state = self._now.reset()
        return after, gain * _SCALE, is_over


def learn(
    method: Method, tracks: Sequence[Track], fees: Sequence[Fee], *, spread: float, seed: int
) -> Numbers:
    x = np.concatenate([track.x for track in tracks])
    if not len(x) or any(len(track.days) < 2 for track in tracks):
        raise ModelInputError("There are too few days to learn from.")
    wide = x.std(axis=0)
    middle, wide = x.mean(axis=0), np.where(wide > 0, wide, 1.0)
    ready = [
        Track(_scaled(track.x, middle, wide), track.open, track.close, track.begins, track.days)
        for track in tracks
    ]
    torch.set_num_threads(1)
    random = np.random.default_rng(seed)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        worlds = _Worlds(ready, fees, spread)
        net = (_dqn if method is Method.DQN else _ppo)(worlds, x.shape[1] + 1, random)
    kept = {f"net.{name}": value.numpy().astype(np.float64) for name, value in net.state_dict().items()}
    return {"middle": middle, "spread": wide, **kept}


def positions(numbers: Numbers, x: Array) -> list[int]:
    """What the agent would hold after each day. It begins with nothing, and never sees a later day."""
    net = _net(x.shape[1] + 1, len(ACTIONS))
    kept = {name: _tensor(value) for name, value in numbers.items() if name.startswith("net.")}
    net.load_state_dict({name.removeprefix("net."): value for name, value in kept.items()})
    scaled = _scaled(x, numbers["middle"], numbers["spread"])
    with torch.no_grad():  # both answers of each day: with nothing in hand, and with the share
        both = [
            net(_tensor(np.column_stack((scaled, np.full(len(x), float(held)))))).argmax(dim=1).tolist()
            for held in ACTIONS
        ]
    found, held = [], 0
    for day in range(len(x)):
        held = both[held][day]
        found.append(held)
    return found


def _dqn(worlds: _Worlds, features: int, random: np.random.Generator) -> nn.Module:
    """Learns what each action is worth, from a memory of old days in mixed order."""
    net = _net(features, len(ACTIONS))
    slow = deepcopy(net)
    steps = torch.optim.Adam(net.parameters(), lr=_LEARNING_RATE)
    states = np.zeros((_MEMORY, features), dtype=np.float32)
    afters, gains = np.zeros_like(states), np.zeros(_MEMORY, dtype=np.float32)
    acts, ends = np.zeros(_MEMORY, dtype=np.int64), np.zeros(_MEMORY, dtype=np.float32)
    for number in range(_STEPS):
        place, state = number % _MEMORY, worlds.state
        if random.random() < max(0.05, 1 - 2 * number / _STEPS):
            action = int(random.integers(len(ACTIONS)))
        else:
            with torch.no_grad():
                action = int(net(_tensor(state)).argmax())
        after, gain, is_over = worlds.step(action)
        states[place], acts[place], gains[place] = state, action, gain
        afters[place], ends[place] = after, float(is_over)
        if number < _BATCH * 4 or number % _LEARN_EVERY:
            continue
        rows = random.integers(0, min(number + 1, _MEMORY), _BATCH)
        with torch.no_grad():
            later = _tensor(afters[rows])
            chosen = net(later).argmax(dim=1, keepdim=True)
            worth = slow(later).gather(1, chosen)[:, 0]
            goal = _tensor(gains[rows]) + _LATER * (1 - _tensor(ends[rows])) * worth
        said = net(_tensor(states[rows])).gather(1, torch.from_numpy(acts[rows])[:, None])[:, 0]
        steps.zero_grad()
        nn.SmoothL1Loss()(said, goal).backward()
        steps.step()
        with torch.no_grad():
            for old, new in zip(slow.parameters(), net.parameters(), strict=True):
                old.lerp_(new, _FOLLOW)
    return net


def _ppo(worlds: _Worlds, features: int, random: np.random.Generator) -> nn.Module:
    """Learns how likely each action should be, in small safe changes."""
    net, judge = _net(features, len(ACTIONS)), _net(features, 1)
    steps = torch.optim.Adam([*net.parameters(), *judge.parameters()], lr=_LEARNING_RATE)
    for _ in range(_STEPS // _ROLLOUT):
        states = np.zeros((_ROLLOUT + 1, features), dtype=np.float32)
        acts, gains = np.zeros(_ROLLOUT, dtype=np.int64), np.zeros(_ROLLOUT)
        ends = np.zeros(_ROLLOUT)
        for number in range(_ROLLOUT):
            states[number] = worlds.state
            with torch.no_grad():
                likely = torch.softmax(net(_tensor(states[number])), dim=0).numpy()
            acts[number] = int(random.random() < likely[1])
            _, gains[number], is_over = worlds.step(int(acts[number]))
            ends[number] = float(is_over)
        states[_ROLLOUT] = worlds.state
        seen, done = _tensor(states[:-1]), torch.from_numpy(acts)[:, None]
        with torch.no_grad():
            worth = judge(_tensor(states))[:, 0].numpy()
            before = torch.log_softmax(net(seen), dim=1).gather(1, done)[:, 0]
        better = _advantages(gains, ends, worth)
        goal = _tensor(better + worth[:-1])
        gain = _tensor((better - better.mean()) / (better.std() + 1e-8))
        for _ in range(_PASSES):
            order = torch.from_numpy(random.permutation(_ROLLOUT))
            for start in range(0, _ROLLOUT, _BATCH):
                rows = order[start : start + _BATCH]
                logs = torch.log_softmax(net(seen[rows]), dim=1)
                ratio = torch.exp(logs.gather(1, done[rows])[:, 0] - before[rows])
                safe = torch.clamp(ratio, 1 - _CLIP, 1 + _CLIP)
                policy = -torch.minimum(ratio * gain[rows], safe * gain[rows]).mean()
                value = ((judge(seen[rows])[:, 0] - goal[rows]) ** 2).mean()
                spread_out = -(logs.exp() * logs).sum(dim=1).mean()
                steps.zero_grad()
                (policy + 0.5 * value - _CURIOUS * spread_out).backward()
                steps.step()
    return net


def _advantages(gains: Array, ends: Array, worth: Array) -> Array:
    """How much better each action was than expected. Nothing is carried over the end of an instrument."""
    found, later = np.zeros(len(gains)), 0.0
    for place in range(len(gains) - 1, -1, -1):
        goes_on = 1 - ends[place]
        surprise = gains[place] + _LATER * worth[place + 1] * goes_on - worth[place]
        later = surprise + _LATER * _SMOOTH * goes_on * later
        found[place] = later
    return found
