"""What volatility may be next. Every forecast uses only the days it is given.

Each model gives the expected average daily variance over the next `horizon` trading days.
"""

from dataclasses import dataclass

import numpy as np

from quantdesk.indicators.models import Array

_WEEK, _MONTH = 5, 22
_FEWEST = 250
_LONGEST = 1000
_GRID = 11
_ZOOMS = 6
_TESTS = 12


def last_month(variances: Array, horizon: int) -> float | None:
    """The simple rival: the next month is like the last one."""
    recent = variances[-horizon:]
    if len(recent) < horizon or not np.isfinite(recent).all():
        return None
    return float(recent.mean())


def _known(values: Array) -> Array | None:
    """The newest unbroken part. None if it is too short or never moves."""
    recent = values[-_LONGEST:]
    holes = np.flatnonzero(~np.isfinite(recent))
    recent = recent[holes[-1] + 1 :] if len(holes) else recent
    return recent if len(recent) >= _FEWEST and np.ptp(recent) > 0 else None


def har(variances: Array, horizon: int) -> float | None:
    """A straight line through the last day, week and month (Corsi's HAR model)."""
    known = _known(variances)
    if known is None:
        return None
    total = np.concatenate(([0.0], np.cumsum(known)))
    days = np.arange(_MONTH - 1, len(known))
    averages = [(total[days + 1] - total[days + 1 - size]) / size for size in (1, _WEEK, _MONTH)]
    inputs = np.stack([np.ones(len(days)), *averages], axis=1)
    past = days[: len(days) - horizon]
    # What followed each past day. The newest days have no full answer yet, so they are left out.
    followed = (total[past + 1 + horizon] - total[past + 1]) / horizon
    scale = known.mean()
    weights = np.linalg.lstsq(inputs[: len(past)] / scale, followed / scale, rcond=None)[0]
    # A line can point below zero or far away, so it stays within what has happened before.
    return float(np.clip(inputs[-1] @ weights, followed.min(), followed.max()))


def _misfit(returns: Array, average: float, alpha: Array, beta: Array) -> tuple[Array, Array]:
    """Minus twice the log-likelihood of each pair, and the variance expected for the next day."""
    variance = np.full(alpha.shape, average)
    cost = np.zeros(alpha.shape)
    base = average * (1 - alpha - beta)
    for square in (returns * returns).tolist():
        cost += np.log(variance) + square / variance
        variance = base + alpha * square + beta * variance
    return cost, variance


def _fit_garch(returns: Array) -> tuple[float, float, float, float]:
    """The best alpha and beta, found on a grid that zooms in. The long average is the measured one."""
    average = float(np.mean(returns * returns))
    low, high = np.array([0.001, 0.0]), np.array([0.5, 0.998])
    best = (0.0, 0.0, average)
    for _ in range(_ZOOMS):
        alpha, beta = (part.ravel() for part in np.meshgrid(*np.linspace(low, high, _GRID).T))
        allowed = alpha + beta < 0.999
        alpha, beta = alpha[allowed], beta[allowed]
        cost, following = _misfit(returns, average, alpha, beta)
        index = int(np.argmin(cost))
        best = (float(alpha[index]), float(beta[index]), float(following[index]))
        width = (high - low) / 4
        low = np.maximum([0.001, 0.0], np.array(best[:2]) - width)
        high = np.minimum([0.5, 0.998], np.array(best[:2]) + width)
    return *best, average


def garch_weights(returns: Array) -> tuple[float, float]:
    alpha, beta, _, _ = _fit_garch(returns)
    return alpha, beta


def garch(returns: Array, horizon: int) -> float | None:
    """GARCH(1,1): a shock fades step by step towards the long average."""
    known = _known(returns)
    if known is None:
        return None
    alpha, beta, following, average = _fit_garch(known)
    fading = (alpha + beta) ** np.arange(horizon)
    return float(average + (following - average) * fading.mean())


@dataclass(frozen=True, slots=True)
class Comparison:
    """Average loss of each model on periods it had not seen. Lower is better (QLIKE)."""

    periods: int
    errors: dict[str, float]


def compare(variances: Array, returns: Array, horizon: int) -> Comparison:
    """Forecast again at up to 12 past dates, each time with only the days before."""
    losses: dict[str, list[float]] = {"har": [], "garch": [], "last_month": []}
    for number in range(_TESTS, 0, -1):
        end = len(variances) - number * horizon
        if end < _FEWEST:
            continue
        actual = float(np.mean(variances[end : end + horizon]))
        guesses = {
            "har": har(variances[:end], horizon),
            "garch": garch(returns[:end], horizon),
            "last_month": last_month(variances[:end], horizon),
        }
        if not np.isfinite(actual) or actual <= 0 or not all(guesses.values()):
            continue
        for name, guess in guesses.items():
            ratio = actual / (guess or np.nan)
            losses[name].append(ratio - float(np.log(ratio)) - 1)
    periods = len(losses["har"])
    return Comparison(
        periods, {name: sum(found) / periods for name, found in losses.items()} if periods else {}
    )
