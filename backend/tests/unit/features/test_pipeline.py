"""Fit on the past, use later. The public interface has no way to do it the other way round."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quantdesk.features import pipeline as module
from quantdesk.features.errors import FeatureError, FutureDataError
from quantdesk.features.models import FeatureTable
from quantdesk.features.pipeline import FittedPipeline, Pipeline

START = datetime(2024, 1, 1, tzinfo=UTC)


def moment(day: int) -> datetime:
    return START + timedelta(days=day)


def table(values: object, names: tuple[str, ...] = ("a", "b")) -> FeatureTable:
    matrix = np.array(values, dtype=np.float64)
    known = tuple(moment(day) for day in range(len(matrix)))
    return FeatureTable(uuid4(), known[-1], known, names, matrix, "hash")


def sample(seed: int = 1, rows: int = 200) -> FeatureTable:
    return table(np.random.default_rng(seed).normal(5, 2, (rows, 2)))


def test_values_by_hand() -> None:
    data = table([[1, 10], [3, 10], [5, 40], [100, -100]])
    fitted, training = Pipeline(clip=0, fewest=3).fit([data], until=moment(2))
    # mean 3 and spread 2 (n - 1); mean 20 and spread 17.32
    np.testing.assert_allclose(training[0].values[:, 0], [-1, 0, 1])
    later = fitted.apply(data)
    assert later.known_at == (moment(3),)
    np.testing.assert_allclose(later.values, [[48.5, -120 / 300**0.5]])


@settings(max_examples=30, deadline=None)
@given(cut=st.integers(40, 198), seed=st.integers(0, 1000))
def test_whatever_happens_later_changes_nothing_that_was_fitted(cut: int, seed: int) -> None:
    data = sample(seed)
    changed = data.values.copy()
    changed[cut + 1 :] = 1e9
    one, _ = Pipeline().fit([data], until=moment(cut))
    two, _ = Pipeline().fit([table(changed)], until=moment(cut))
    assert one.summary == two.summary


def test_the_fitted_period_cannot_be_used_as_new_data() -> None:
    data = sample()
    fitted, training = Pipeline().fit([data], until=moment(100))
    assert fitted.apply(data).known_at[0] == moment(101)
    assert len(training[0].known_at) == 101
    with pytest.raises(FeatureError, match="nothing"):
        fitted.apply(data.until(moment(100)))


def test_there_is_no_other_way_to_make_or_change_a_fitted_pipeline() -> None:
    fitted, _ = Pipeline().fit([sample()], until=moment(100))
    with pytest.raises(TypeError):
        FittedPipeline(object(), fitted.until, fitted.names, fitted.summary)
    with pytest.raises(AttributeError):
        fitted.until = moment(5)  # type: ignore[misc]
    public = {name for name in dir(fitted) if not name.startswith("_")}
    assert public == {"apply", "names", "summary", "until"}
    assert {name for name in dir(Pipeline()) if not name.startswith("_")} == {"clip", "fewest", "fit"}
    assert set(module.__all__) == {"FittedPipeline", "Pipeline"}


def test_a_promise_about_days_that_are_not_there_is_refused() -> None:
    with pytest.raises(FutureDataError):
        Pipeline().fit([sample()], until=moment(200))
    with pytest.raises(FeatureError):
        Pipeline().fit([sample()], until=datetime(2024, 3, 1))  # noqa: DTZ001


def test_the_table_cannot_be_changed_after_it_was_made() -> None:
    data = sample()
    with pytest.raises(ValueError, match="read-only"):
        data.values[0, 0] = 1


def test_missing_values_stay_missing_and_are_not_zero() -> None:
    values = np.random.default_rng(1).normal(0, 1, (100, 2))
    values[3, 0] = np.nan
    values[80, 1] = np.nan
    fitted, training = Pipeline().fit([table(values)], until=moment(60))
    assert np.isnan(training[0].values[3, 0])
    assert np.isnan(fitted.apply(table(values)).values[80 - 61, 1])


def test_wild_values_are_clipped_at_the_limits_of_the_past() -> None:
    values = np.random.default_rng(1).normal(0, 1, (300, 2))
    values[250] = 1e6
    fitted, training = Pipeline(clip=0.01).fit([table(values)], until=moment(200))
    assert fitted.apply(table(values)).values.max() == pytest.approx(training[0].values.max())


def test_several_instruments_share_one_fit() -> None:
    one, two = sample(1), sample(2)
    fitted, training = Pipeline(clip=0).fit([one, two], until=moment(100))
    both = np.concatenate([part.values for part in training])
    np.testing.assert_allclose(both.mean(axis=0), 0, atol=1e-12)
    np.testing.assert_allclose(both.std(axis=0, ddof=1), 1)
    assert fitted.names == ("a", "b")


def test_unusable_data_is_refused() -> None:
    constant = np.ones((100, 2))
    few = np.random.default_rng(1).normal(0, 1, (100, 2))
    few[:, 1] = np.nan
    for bad in (table(constant), table(few), sample().until(moment(5))):
        with pytest.raises(FeatureError):
            Pipeline().fit([bad], until=bad.known_at[-1])
    with pytest.raises(FeatureError):
        Pipeline().fit([], until=moment(1))
    fitted, _ = Pipeline().fit([sample()], until=moment(100))
    with pytest.raises(FeatureError):
        fitted.apply(table(np.ones((150, 2)), ("b", "a")))


@pytest.mark.parametrize(
    "change",
    [
        {"known": (moment(1), moment(0))},
        {"known": (moment(0), moment(0))},
        {"as_of": moment(0)},
        {"names": ("a", "a")},
        {"names": ("a",)},
    ],
)
def test_a_wrong_table_is_refused(change: dict[str, object]) -> None:
    values = {"known": (moment(0), moment(1)), "as_of": moment(1), "names": ("a", "b")} | change
    with pytest.raises(FeatureError):
        FeatureTable(uuid4(), values["as_of"], values["known"], values["names"], np.ones((2, 2)), "")  # type: ignore[arg-type]
