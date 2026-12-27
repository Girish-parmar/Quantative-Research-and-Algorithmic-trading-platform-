"""Logistic regression, forest and boosting. scikit-learn finds the numbers, and we keep only those."""

from typing import Any, Protocol

import numpy as np

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import Array, Method, Numbers

_TREES = 200
_SMALLEST_LEAF = 20
_STEP = 0.03
"""Small and careful models, because prices are mostly noise. All of these are my choices."""


class Library(Protocol):
    def fit(self, x: Array, y: Array) -> Any: ...
    def predict_proba(self, x: Array) -> Array: ...


def library_model(method: Method, seed: int) -> Library:
    # Loaded only here, because the other processes only read the numbers and never learn.
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression

    model: Library
    if method is Method.LOGISTIC:
        model = LogisticRegression(alpha=10.0)
    elif method is Method.FOREST:
        model = RandomForestClassifier(
            _TREES, max_depth=4, min_samples_leaf=_SMALLEST_LEAF, random_state=seed, n_jobs=1
        )
    else:
        model = GradientBoostingClassifier(
            n_estimators=_TREES, learning_rate=_STEP, max_depth=2, min_samples_leaf=_SMALLEST_LEAF,
            subsample=0.5, init="zero", random_state=seed,
        )  # fmt: skip
    return model


def learn(method: Method, x: Array, y: Array, *, seed: int) -> Numbers:
    if method is Method.DUMMY:
        return {"up": np.array([(y.sum() + 1) / (len(y) + 2)])}
    if len(np.unique(y)) < 2:
        raise ModelInputError("All rows have the same answer, so there is nothing to learn.")
    spread = x.std(axis=0)
    scale = {"middle": x.mean(axis=0), "spread": np.where(spread > 0, spread, 1.0)}
    model: Any = library_model(method, seed)
    model.fit((x - scale["middle"]) / scale["spread"], y)
    if method is Method.LOGISTIC:
        return scale | {"weights": model.coef_[0], "base": model.intercept_}
    return scale | _numbers_of([tree.tree_ for tree in np.ravel(model.estimators_)])


def chances(method: Method, numbers: Numbers, x: Array) -> Array:
    """The probability of "up" for each row."""
    if method is Method.DUMMY:
        return np.full(len(x), numbers["up"][0])
    scaled = (x - numbers["middle"]) / numbers["spread"]
    if method is Method.LOGISTIC:
        return _sigmoid(scaled @ numbers["weights"] + numbers["base"][0])
    leaves = _leaves(numbers, scaled)
    if method is Method.FOREST:
        found: Array = leaves.mean(axis=1)
        return found
    return _sigmoid(_STEP * leaves.sum(axis=1))


def _sigmoid(line: Array) -> Array:
    found: Array = 1 / (1 + np.exp(-line))
    return found


def _numbers_of(trees: list[Any]) -> Numbers:
    """All trees behind each other. A leaf has no children and holds its answer."""
    starts = np.cumsum([0, *(tree.node_count for tree in trees)])[:-1]
    return {
        "roots": starts.astype(np.float64),
        "left": np.concatenate(
            [
                np.where(t.children_left < 0, -1, t.children_left + s)
                for t, s in zip(trees, starts, strict=True)
            ]
        ).astype(np.float64),
        "right": np.concatenate([t.children_right + s for t, s in zip(trees, starts, strict=True)]).astype(
            np.float64
        ),
        "feature": np.concatenate([t.feature for t in trees]).astype(np.float64),
        "limit": np.concatenate([t.threshold for t in trees]),
        "answer": np.concatenate([t.value[:, 0, -1] for t in trees]),
    }


def _leaves(numbers: Numbers, x: Array) -> Array:
    """The answer of each tree for each row. The library compares numbers with 32 bits, so we do too."""
    left, right, feature = (numbers[name].astype(np.intp) for name in ("left", "right", "feature"))
    small, rows = x.astype(np.float32), np.arange(len(x))[:, None]
    now = np.tile(numbers["roots"].astype(np.intp), (len(x), 1))
    while (inside := left[now] >= 0).any():
        goes_left = small[rows, feature[now]] <= numbers["limit"][now]
        now = np.where(inside, np.where(goes_left, left[now], right[now]), now)
    found: Array = numbers["answer"][now]
    return found
