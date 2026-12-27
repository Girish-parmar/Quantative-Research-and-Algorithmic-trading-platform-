"""Three small networks. Only this file loads PyTorch, and only when a network is used.

They stop learning when later days, which they do not learn from, are no longer answered better. Sources:
Hochreiter and Schmidhuber, "Long Short-Term Memory" (1997); Vaswani and others, "Attention Is All You Need"
(2017); Prechelt, "Early Stopping - But When?" (1998).
"""

from copy import deepcopy

import numpy as np
import torch
from torch import Tensor, nn

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import Array, Method, Numbers, Places, Samples

_WIDTH = 16
_BATCH = 128
_MOST_ROUNDS = 60
_PATIENCE = 6
_LEARNING_RATE = 3e-3
_DECAY = 1e-3
_DROPOUT = 0.1
"""Small networks, because there are few days and much noise. All of these are my choices."""
_CHECKED = 5
"""The last fifth of the days decides when to stop."""


class Forward(nn.Module):
    """Sees only the last day."""

    def __init__(self, features: int, window: int) -> None:
        super().__init__()
        self.inside = nn.Sequential(
            nn.Linear(features, _WIDTH), nn.ReLU(), nn.Dropout(_DROPOUT), nn.Linear(_WIDTH, _WIDTH), nn.ReLU()
        )
        self.out = nn.Linear(_WIDTH, 1)

    def forward(self, x: Tensor) -> Tensor:
        found: Tensor = self.out(self.inside(x[:, -1]))
        return found


class Lstm(nn.Module):
    def __init__(self, features: int, window: int) -> None:
        super().__init__()
        self.inside = nn.LSTM(features, _WIDTH, batch_first=True)
        self.out = nn.Linear(_WIDTH, 1)

    def forward(self, x: Tensor) -> Tensor:
        found: Tensor = self.out(self.inside(x)[0][:, -1])
        return found


class Transformer(nn.Module):
    def __init__(self, features: int, window: int) -> None:
        super().__init__()
        self.into = nn.Linear(features, _WIDTH)
        self.place = nn.Parameter(torch.randn(window, _WIDTH) * 0.1)
        """Which day it is. Without it the order of the days would be lost."""
        self.inside = nn.TransformerEncoderLayer(
            _WIDTH, 2, 2 * _WIDTH, _DROPOUT, batch_first=True, norm_first=True
        )
        self.out = nn.Linear(_WIDTH, 1)

    def forward(self, x: Tensor) -> Tensor:
        found: Tensor = self.out(self.inside(self.into(x) + self.place)[:, -1])
        return found


_KINDS: dict[Method, type[nn.Module]] = {
    Method.FORWARD: Forward,
    Method.LSTM: Lstm,
    Method.TRANSFORMER: Transformer,
}


def hold_back(begins: Array, ends: Array) -> tuple[Places, Places]:
    """The rows to learn from, and the later ones that decide when to stop. No answer reaches into those."""
    days = np.unique(begins)
    first = days[len(days) - max(len(days) // _CHECKED, 1)]
    return np.flatnonzero(ends < first), np.flatnonzero(begins >= first)


def learn(method: Method, samples: Samples, *, seed: int) -> Numbers:
    if len(np.unique(samples.y)) < 2:
        raise ModelInputError("All rows have the same answer, so there is nothing to learn.")
    learned, checked = hold_back(samples.begins, samples.ends)
    x, y = samples.x[learned], samples.y[learned]
    spread = x[:, -1].std(axis=0)
    middle, spread = x[:, -1].mean(axis=0), np.where(spread > 0, spread, 1.0)
    torch.set_num_threads(1)  # the other processes need the computer too, and one thread always repeats
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        net = _KINDS[method](x.shape[2], x.shape[1])
        _start_as_the_dummy(net, float(np.clip(y.mean(), 0.01, 0.99)))
        _teach(
            net, _ready(x, middle, spread), _tensor(y), _ready(samples.x[checked], middle, spread),
            _tensor(samples.y[checked]),
        )  # fmt: skip
    kept = {f"net.{name}": value.numpy().astype(np.float64) for name, value in net.state_dict().items()}
    return {"middle": middle, "spread": spread, "window": np.array([float(x.shape[1])]), **kept}


def chances(method: Method, numbers: Numbers, x: Array) -> Array:
    """The probability of "up" for each row."""
    net = _KINDS[method](len(numbers["middle"]), int(numbers["window"][0]))
    kept = {name: _tensor(value) for name, value in numbers.items() if name.startswith("net.")}
    net.load_state_dict({name.removeprefix("net."): value for name, value in kept.items()})
    net.eval()
    with torch.no_grad():
        found: Array = torch.sigmoid(net(_ready(x, numbers["middle"], numbers["spread"]))[:, 0]).numpy()
    return found.astype(np.float64)


def _tensor(values: Array) -> Tensor:
    return torch.from_numpy(values.astype(np.float32))


def _ready(x: Array, middle: Array, spread: Array) -> Tensor:
    """Extreme values are cut at ten times the usual spread, so that one strange day cannot take over."""
    return _tensor(np.clip((x - middle) / spread, -10, 10))


def _start_as_the_dummy(net: nn.Module, up: float) -> None:
    """Before the first round it says the same as the dummy. If nothing helps, this is what stays."""
    out = net.get_submodule("out")
    if isinstance(out, nn.Linear):
        nn.init.zeros_(out.weight)
        nn.init.constant_(out.bias, float(np.log(up / (1 - up))))


def _teach(net: nn.Module, x: Tensor, y: Tensor, later_x: Tensor, later_y: Tensor) -> None:
    mistake = nn.BCEWithLogitsLoss()
    steps = torch.optim.AdamW(net.parameters(), lr=_LEARNING_RATE, weight_decay=_DECAY)

    def now() -> float:
        net.eval()
        with torch.no_grad():
            return float(mistake(net(later_x)[:, 0], later_y))

    best, kept, waited = now(), deepcopy(net.state_dict()), 0
    for _ in range(_MOST_ROUNDS):
        net.train()
        order = torch.randperm(len(x))
        for start in range(0, len(x), _BATCH):
            rows = order[start : start + _BATCH]
            steps.zero_grad()
            mistake(net(x[rows])[:, 0], y[rows]).backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            steps.step()
        found = now()
        waited += 1
        if found < best:
            best, kept, waited = found, deepcopy(net.state_dict()), 0
        if waited >= _PATIENCE:
            break
    net.load_state_dict(kept)
