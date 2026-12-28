"""A saved model is only numbers. They give the same answers as the library that found them."""

import numpy as np
import pytest

from quantdesk.ml.classic import chances, learn, library_model
from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import Array, Method

CLASSIC = (Method.LOGISTIC, Method.FOREST, Method.BOOSTING)


def rows(count: int = 900, seed: int = 1) -> tuple[Array, Array]:
    """The first column decides, the second one is on another scale, and the third means nothing."""
    random = np.random.default_rng(seed)
    x = random.normal(0, 1, (count, 3)) * np.array([0.01, 100.0, 1.0])
    y = (x[:, 0] * 100 + random.normal(0, 1, count) > 0).astype(np.float64)
    return x, y


@pytest.mark.parametrize("method", CLASSIC)
def test_the_numbers_say_the_same_as_the_library(method: Method) -> None:
    x, y = rows()
    new, _ = rows(400, 2)
    kept = learn(method, x, y, seed=3)
    assert all(isinstance(value, np.ndarray) and value.dtype != object for value in kept.values())
    scaled = (new - x.mean(axis=0)) / x.std(axis=0)
    model = library_model(method, 3).fit((x - x.mean(axis=0)) / x.std(axis=0), y)
    assert chances(method, kept, new) == pytest.approx(model.predict_proba(scaled)[:, 1], abs=1e-6)


@pytest.mark.parametrize("method", CLASSIC)
def test_a_pattern_is_found_and_the_same_seed_repeats(method: Method) -> None:
    x, y = rows()
    new, truth = rows(2000, 2)
    kept = learn(method, x, y, seed=3)
    found = chances(method, kept, new)
    assert ((found > 0.5) == (truth == 1)).mean() > 0.6
    assert (chances(method, learn(method, x, y, seed=3), new) == found).all()
    assert ((found > 0) & (found < 1)).all()


def test_the_dummy_only_knows_how_often_it_was_up() -> None:
    x, _ = rows(10)
    y = np.array([1.0] * 7 + [0.0] * 3)
    found = chances(Method.DUMMY, learn(Method.DUMMY, x, y, seed=0), rows(5)[0])
    assert found == pytest.approx([8 / 12] * 5)  # one up and one down more, so it is never quite sure


def test_a_feature_that_never_moves_does_no_harm() -> None:
    x, y = rows()
    x[:, 2] = 5.0
    for method in CLASSIC:
        assert np.isfinite(chances(method, learn(method, x, y, seed=1), x)).all()


def test_what_cannot_be_learned_is_refused() -> None:
    x, y = rows()
    for method in CLASSIC:
        with pytest.raises(ModelInputError, match="same answer"):
            learn(method, x, np.ones(len(y)), seed=1)
