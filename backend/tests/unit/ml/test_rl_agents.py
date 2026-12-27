"""Agents learn by trading. They are compared with doing nothing, holding, and trading at random."""

import tomllib
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from backtest_samples import noise
from ml_samples import OWNER, ModelDesk
from validation_samples import momentum

from quantdesk.ml.errors import ModelInputError
from quantdesk.ml.models import AGENTS, SEEDS, Array, Method, Report, TradingLine
from quantdesk.ml.rl_agents import _advantages, learn, positions
from quantdesk.ml.rl_env import Track, TradingEnv, play, random_actions, trading_folds
from quantdesk.ml.service import Traded, judge_agent

GATES = Path(__file__).resolve().parents[4] / "config" / "gates.toml"


def track(count: int = 400, seed: int = 1) -> Track:
    """The first feature says what the next day brings. The second feature means nothing."""
    random = np.random.default_rng(seed)
    told = random.normal(0, 1, (count, 2)) * np.array([1.0, 50.0])
    moves = np.append(0, 0.01 * told[:-1, 0] + random.normal(0, 0.003, count - 1))
    close = 100 * np.exp(np.cumsum(moves))
    first = np.append(100, close[:-1])
    days = tuple(date(2024, 1, 1) + timedelta(days=number) for number in range(count))
    return Track(told, first, close, np.arange(count, dtype=np.float64), days)


def no_fee(is_buy: bool, shares: float, price: float, day: date) -> float:
    return 0.0


def growth(one: Track, actions: list[int]) -> float:
    return float(np.prod(1 + play(TradingEnv(one, no_fee, spread=0.0005), actions)) - 1)


@pytest.mark.parametrize("method", sorted(AGENTS))
def test_an_agent_learns_what_the_features_say(method: Method) -> None:
    first, second = track(seed=1), track(seed=2)
    kept = learn(method, [first, second], [no_fee, no_fee], spread=0.0005, seed=1)
    new = track(seed=3)
    actions = positions(kept, new.x[:-1])
    agreed = np.mean(np.array(actions) == (new.x[:-1, 0] > 0))
    assert agreed > 0.85
    assert growth(new, actions) > growth(new, [1] * 399)
    assert all(type(value) is np.ndarray and value.dtype == np.float64 for value in kept.values())
    # one day after the other gives the same as all at once, so no later day is seen
    assert positions(kept, new.x[:50]) == actions[:50]


@pytest.mark.parametrize("method", sorted(AGENTS))
def test_the_same_seed_repeats(method: Method, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quantdesk.ml.rl_agents._STEPS", 1200)
    one, two, three = (learn(method, [track()], [no_fee], spread=0.0005, seed=seed) for seed in (1, 1, 2))
    assert all((one[name] == two[name]).all() for name in one)
    assert any((one[name] != three[name]).any() for name in one)


@pytest.mark.parametrize("method", sorted(AGENTS))
def test_if_every_deal_is_too_expensive_it_hardly_trades(method: Method) -> None:
    kept = learn(method, [track()], [no_fee], spread=0.10, seed=1)
    actions = positions(kept, track(seed=2).x)
    assert np.count_nonzero(np.diff([0, *actions])) <= 12  # following the feature would need about 200


def test_a_gain_is_not_carried_into_the_next_instrument() -> None:
    gains, ends, worth = np.array([0.0, 0.0, 5.0]), np.array([0.0, 1.0, 0.0]), np.zeros(4)
    found = _advantages(gains, ends, worth)
    assert found.tolist() == [0.0, 0.0, 5.0]
    assert _advantages(gains, np.zeros(3), worth)[0] == pytest.approx(5 * (0.9 * 0.95) ** 2)


def test_it_remembers_what_it_holds() -> None:
    """Made by hand: buy if the feature is above 1, and then keep the share."""
    numbers: dict[str, Array] = {"middle": np.zeros(1), "spread": np.ones(1)}
    for layer, shape in ((0, (32, 2)), (2, (32, 32)), (4, (2, 32))):
        numbers |= {f"net.{layer}.weight": np.zeros(shape), f"net.{layer}.bias": np.zeros(shape[0])}
    numbers["net.0.weight"][0] = [5, 10]
    numbers["net.0.bias"][0] = -5
    numbers["net.2.weight"][0, 0] = numbers["net.4.weight"][1, 0] = 5
    assert positions(numbers, np.array([[0.0], [2.0], [0.0], [0.0]])) == [0, 1, 1, 1]


# ---- the comparison ----


def test_an_agent_has_to_beat_nothing_holding_and_luck() -> None:
    random = np.random.default_rng(1)

    def run(mean: float) -> list[Traded]:
        return [Traded(random.normal(mean, 0.001, 300), 9, 0.01, 0.5)]

    good, weak = [run(0.002) for _ in range(5)], [run(0.0) for _ in range(20)]
    same = [run(0.002) for _ in range(20)]
    flat, high = run(0.0), run(0.004)

    def passes(
        agent: list[list[Traded]], holding: list[Traded], luck: list[list[Traded]], needed: float = 2
    ) -> bool:
        return judge_agent(Method.PPO, agent, holding, luck, needed, 0.05).passed

    assert passes(good, flat, weak)
    assert not passes(good, high, weak)  # holding was better
    assert not passes(good, flat, same)  # luck was as good
    assert not passes(good, flat, weak, needed=1000)
    assert not passes([run(-0.002) for _ in range(5)], run(-0.004), [run(-0.006)] * 20)  # it lost less


async def test_it_never_learns_from_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    learned: list[float] = []

    def spy(method: Method, tracks: list[Track], fees: object, **more: object) -> dict[str, Array]:
        learned.append(max(float(one.begins[-1]) for one in tracks))
        return {}

    monkeypatch.setattr("quantdesk.ml.rl_agents.learn", spy)
    monkeypatch.setattr("quantdesk.ml.rl_agents.positions", lambda numbers, x: [0] * len(x))
    report = await ModelDesk(noise(400, 5), noise(400, 6)).report(methods=(Method.DQN,))
    first = [period.first.timestamp() for period in report.periods for _ in range(SEEDS)]
    assert len(learned) == 4 * SEEDS
    assert all(last < begin for last, begin in zip(learned, first, strict=True))
    assert [period.learned_until.timestamp() for period in report.periods] == learned[::SEEDS]


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enough for the plan of the comparison, but not for a good agent."""
    monkeypatch.setattr("quantdesk.ml.rl_agents._STEPS", 1200)


def named(report: Report) -> dict[str, TradingLine]:
    return {line.name: line for line in report.trading}


@pytest.mark.usefixtures("quick")
async def test_the_three_simple_ones_are_always_there() -> None:
    desk = ModelDesk(noise(400, 5), noise(400, 6))
    report = await desk.report(methods=(Method.DQN,))
    assert [line.name for line in report.trading] == ["nothing", "holding", "random", "dqn"]
    lines = named(report)
    assert (lines["nothing"].total_return, lines["nothing"].trades) == (0, 0)
    assert lines["holding"].trades == 2 * 4  # each share is bought once in each part
    agent = lines["dqn"]
    assert len(agent.seeds) == SEEDS
    assert agent.against_nothing is not None
    assert agent.against_holding is not None
    assert agent.better_than_random is not None
    assert not report.lines
    assert report.attempts == 1
    for line in report.trading[1:]:
        assert line.trades > 0
        assert line.costs > 0  # shown beside every return


async def test_a_planted_pattern_is_found() -> None:
    report = await ModelDesk(momentum(700, 3), momentum(700, 4)).report(methods=(Method.PPO,), parts=2)
    agent = named(report)["ppo"]
    assert agent.passed
    assert report.best is Method.PPO
    assert (agent.better_than_random or 0) > 0.95
    assert agent.total_return > named(report)["holding"].total_return


async def test_agents_without_skill_almost_never_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule of the owner for luck. On random prices every agent is as good as one that guesses."""
    marks = tomllib.loads(GATES.read_text())["random_data_test"]
    monkeypatch.setattr("quantdesk.ml.service.RANDOM_RUNS", 50)
    monkeypatch.setattr("quantdesk.ml.rl_agents.learn", lambda *_, seed, **more: {"seed": np.array([seed])})

    def guess(numbers: dict[str, Array], x: Array) -> list[int]:
        random = np.random.default_rng([int(numbers["seed"][0]), len(x)])
        often = random.uniform(0.02, 0.5)
        return [int(value) for value in np.cumsum(random.random(len(x)) < often) % 2]

    monkeypatch.setattr("quantdesk.ml.rl_agents.positions", guess)
    passed = 0
    for seed in range(marks["runs"]):
        report = await ModelDesk(noise(260, seed)).report(methods=(Method.DQN,), parts=2, seed=seed)
        passed += report.trading[-1].passed
    print(f"{passed} of {marks['runs']} passed.")
    assert passed <= marks["runs"] * marks["max_false_pass_rate"]


@pytest.mark.usefixtures("quick")
async def test_a_market_that_only_rises_makes_no_agent_good() -> None:
    """Holding is enough here. An agent that also earns is not better."""
    steps = np.random.default_rng(1).normal(0.002, 0.002, 400)
    rising = [round(float(value), 2) for value in 100 * np.exp(np.cumsum(steps))]
    report = await ModelDesk(rising).report(methods=(Method.PPO,), parts=2)
    assert named(report)["holding"].total_return > 0.2
    assert not named(report)["ppo"].passed
    assert report.best is None
    assert any("No agent was better" in note for note in report.notes)


def test_random_trading_trades_as_often_as_the_agent() -> None:
    random = np.random.default_rng(1)
    actions = [1, 1, 1, 0, 0, 0, 0, 0, 1, 1] * 50
    made: list[Array] = [np.array(random_actions(actions, random)) for _ in range(200)]
    assert np.mean([line.mean() for line in made]) == pytest.approx(0.5, abs=0.03)
    changes = np.count_nonzero(np.diff(actions))
    assert np.mean([np.count_nonzero(np.diff(line)) for line in made]) == pytest.approx(changes, rel=0.1)
    assert random_actions([1] * 20, random) == [1] * 20
    assert random_actions([0] * 20, random) == [0] * 20


def test_the_last_day_to_learn_is_over_before_the_test() -> None:
    """The result of a decision is known one day later."""
    begins = np.arange(100, dtype=np.float64)
    for last, first, end in trading_folds([begins], 4):
        assert last == first - 1
        assert end > first
    assert next(iter(trading_folds([begins], 4)))[1] == 50


async def test_agents_have_a_run_of_their_own() -> None:
    desk = ModelDesk(momentum(400, 3))
    with pytest.raises(ModelInputError, match="run of its own"):
        await desk.service.ask(desk.wish(methods=(Method.DQN, Method.LOGISTIC)), by=OWNER, key="a-long-key")
    for spread in (-0.1, 0.2, float("nan")):
        with pytest.raises(ModelInputError, match="spread"):
            await desk.service.ask(
                desk.wish(methods=(Method.DQN,), spread=spread), by=OWNER, key="a-long-key"
            )
