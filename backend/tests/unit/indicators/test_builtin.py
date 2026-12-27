import numpy as np
import pytest
from indicator_samples import REFERENCE, bars_of, numbers, reference_bars

from quantdesk.indicators.builtin import BUILT_IN
from quantdesk.indicators.errors import IndicatorError, LookAheadError
from quantdesk.indicators.models import Bars, Values
from quantdesk.indicators.registry import Registry, cut_lengths, require_no_future
from quantdesk.parameters.errors import ParameterError

REGISTRY = Registry(BUILT_IN)
NAN = float("nan")


@pytest.mark.parametrize("name", sorted(REFERENCE["expected"]))
def test_built_ins_match_reference_values(name: str) -> None:
    found = REGISTRY.compute(name, {}, reference_bars())
    for output, expected in REFERENCE["expected"][name].items():
        np.testing.assert_allclose(found[output], numbers(expected), rtol=1e-9, atol=1e-9, err_msg=output)


def test_vwap_by_hand_starts_again_each_day() -> None:
    half_day = 43_200
    time = np.array([0, half_day, 2 * half_day])
    high, low, close = np.array([12.0, 22, 32]), np.array([8.0, 18, 28]), np.array([10.0, 20, 30])
    bars = Bars(time, close, high, low, close, np.array([100.0, 300, 50]))
    # day 1: (10 x 100 + 20 x 300) / 400 = 17.5; day 2 begins again at 30
    np.testing.assert_allclose(REGISTRY.compute("vwap", {}, bars)["value"], [10, 17.5, 30])


def test_vwap_without_volume_has_no_value() -> None:
    assert np.isnan(REGISTRY.compute("vwap", {}, bars_of([10, 11], volume=0))["value"]).all()


@pytest.mark.parametrize("name", sorted(REGISTRY.names))
def test_no_built_in_uses_the_future(name: str) -> None:
    bars = reference_bars()
    full = REGISTRY.compute(name, {}, bars)
    lengths = cut_lengths(len(bars), 1)
    require_no_future(full, [REGISTRY.compute(name, {}, bars.first(size)) for size in lengths])


@pytest.mark.parametrize("name", sorted(REGISTRY.names))
def test_too_few_or_flat_prices_give_no_wrong_value(name: str) -> None:
    empty = REGISTRY.compute(name, {}, bars_of([]))
    short = REGISTRY.compute(name, {}, bars_of([10.0]))
    assert all(len(values) == 0 for values in empty.values())
    if name != "vwap":
        assert all(np.isnan(values).all() for values in short.values())
    flat = Bars(*(np.full(100, 5.0) for _ in range(6)))
    for values in REGISTRY.compute(name, {}, flat).values():
        assert not np.isinf(values).any()


def test_rsi_of_a_flat_price_has_no_value_and_of_a_rise_is_100() -> None:
    assert np.isnan(REGISTRY.compute("rsi", {}, bars_of([5.0] * 40))["value"]).all()
    assert REGISTRY.compute("rsi", {}, bars_of([float(n) for n in range(1, 41)]))["value"][-1] == 100


def test_parameters_are_checked() -> None:
    bars = reference_bars()
    assert np.isnan(REGISTRY.compute("sma", {"period": 5}, bars)["value"][:4]).all()
    assert not np.isnan(REGISTRY.compute("sma", {"period": 5}, bars)["value"][4])
    for wrong in ({"period": 0}, {"period": 2.5}, {"other": 3}):
        with pytest.raises(ParameterError):
            REGISTRY.compute("sma", wrong, bars)
    with pytest.raises(IndicatorError, match="nothing"):
        REGISTRY.compute("nothing", {}, bars)


def results(function: object, bars: Bars) -> tuple[Values, list[Values]]:
    run = function  # a plain function on closing prices
    lengths = cut_lengths(len(bars), 5)
    return {"value": run(bars.close)}, [{"value": run(bars.first(n).close)} for n in lengths]  # type: ignore[operator]


@pytest.mark.parametrize(
    "cheat",
    [
        lambda close: np.append(close[1:], NAN),  # tomorrow's price
        lambda close: close / close.max(),  # the highest price of the whole period
        lambda close: (close - close.mean()) / close.std(),
        lambda close: np.where(np.arange(len(close)) == 50, close[-1], close),  # only one bar
        lambda close: np.convolve(close, np.ones(5) / 5, mode="same"),  # a centred average
    ],
)
def test_an_indicator_that_uses_the_future_is_caught(cheat: object) -> None:
    full, cuts = results(cheat, reference_bars())
    with pytest.raises(LookAheadError):
        require_no_future(full, cuts)


def test_an_honest_function_passes() -> None:
    full, cuts = results(lambda close: close * 2, reference_bars())
    require_no_future(full, cuts)


def test_a_short_sample_is_cut_at_every_bar_and_a_long_one_at_many() -> None:
    assert cut_lengths(10, 1) == list(range(1, 10))
    long = cut_lengths(5000, 20)
    assert (len(long), long[0], long[-1]) == (300, 20, 4999)


def test_two_indicators_cannot_have_one_name() -> None:
    with pytest.raises(IndicatorError):
        Registry([*BUILT_IN, BUILT_IN[0]])
