"""Compares ways to divide money, on days that each of them did not know. Equal weight is always there."""

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from math import isfinite
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np

from quantdesk.core.clock import Clock
from quantdesk.core.errors import ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.performance.metrics import measure
from quantdesk.performance.models import DayValue
from quantdesk.portfolio_opt.errors import PortfolioPlanError
from quantdesk.portfolio_opt.methods import Array, Limits, Method, covariance, risk_shares, weights
from quantdesk.portfolio_opt.models import Line, Material, Plan, Wish
from quantdesk.portfolio_opt.ports import Plans, Returns
from quantdesk.validation.splits import walk_forward

FEWEST_DAYS = 120
MOST_ITEMS = 100
REBALANCE = 21
"""Trading days, about one month. All three are my choices."""
_MOVE = 0.10
_NEW_YORK = ZoneInfo("America/New_York")


def owners_limits(each: float, exposure: float, loss_in_a_move: float) -> Limits:
    """If everything falls by 10%, the loss stays inside the owner's limit. So not all money can be used."""
    return Limits(each, min(exposure, round(loss_in_a_move / _MOVE, 9), 1.0))


def compare(
    material: Material, methods: Sequence[Method], limits: Limits, cost_rate: float
) -> tuple[Line, ...]:
    others = [method for method in methods if method is not Method.EQUAL]
    return tuple(_line(material, method, limits, cost_rate) for method in (Method.EQUAL, *others))


def _line(material: Material, method: Method, limits: Limits, cost_rate: float) -> Line:
    """Choose from all days before, wait one day, hold for a month, and choose again."""
    table, days = material.table, material.days
    first = len(days) // 2
    parts = max((len(days) - first - 1) // REBALANCE, 1)
    held, cash, turnover, paid = np.zeros(table.shape[1]), 1.0, 0.0, 0.0
    values: list[DayValue] = []
    chosen_on, choices = [], []
    for split in walk_forward(len(days), parts, first=first, gap=1):
        wanted = weights(method, table[list(split.train)], limits)
        account = float(held.sum()) + cash
        moved = float(np.abs(wanted * account - held).sum())
        turnover += moved / account
        paid += moved * cost_rate
        account -= moved * cost_rate
        held, cash = wanted * account, account * (1 - float(wanted.sum()))
        chosen_on.append(days[split.train[-1]])
        choices.append(_plain(wanted))
        if not values:
            values.append(DayValue(days[split.test[0]] - timedelta(days=1), 1.0, 1.0))
        for place in split.test:
            held = held * (1 + table[place])
            values.append(DayValue(days[place], float(held.sum()) + cash, 1.0))
    now = weights(method, table, limits)
    return Line(
        method=method, weights=_plain(now), cash=1 - float(now.sum()),
        risk_shares=_plain(risk_shares(now, covariance(table))), past=measure(values), turnover=turnover,
        costs=paid, chosen_on=tuple(chosen_on), choices=tuple(choices),
    )  # fmt: skip


def _plain(line: Array) -> tuple[float, ...]:
    return tuple(round(float(value), 9) for value in line)


class PlanService:
    def __init__(self, plans: Plans, prices: Returns, clock: Clock, limits: Limits) -> None:
        self.prices = prices
        self._plans = plans
        self._clock = clock
        self._limits = limits

    async def make(self, wish: Wish, *, by: UUID, key: str) -> Plan:
        """A proposal. Nothing is bought or sold."""
        known = await self._plans.find(by, key)
        if known is not None:
            if known.wish != wish:
                raise PortfolioPlanError("This key was already used for something else.")
            return known
        now = self._clock.now()
        limits = self._check(wish)
        if wish.end >= now.astimezone(_NEW_YORK).date():
            raise PortfolioPlanError("The last day must be over.")
        material = await self.prices.load(wish, now)
        if len(material.days) < FEWEST_DAYS:
            raise PortfolioPlanError(
                f"All of them together have {len(material.days)} days. At least {FEWEST_DAYS} are needed."
            )
        lines = await asyncio.to_thread(compare, material, wish.methods, limits, wish.cost_rate)
        notes = [*material.notes, f"{len(lines)} methods were compared. The best of them can be luck."]
        if len(material.names) * limits.each <= limits.total + 1e-9:
            notes.append(
                "With so few items every one of them is at its limit, so all methods give the same weights. "
                "Use more items or less of the money."
            )
        plan = Plan(
            new_id(), wish, material.names, limits.each, limits.total, lines, material.data, tuple(notes),
            by, now,
        )  # fmt: skip
        return await self._plans.add(plan, key)

    def _check(self, wish: Wish) -> Limits:
        if not 2 <= len(wish.items) <= MOST_ITEMS:
            raise PortfolioPlanError(f"Choose between 2 and {MOST_ITEMS} items.")
        for what in (wish.items, wish.methods):
            if len(set(what)) != len(what):
                raise PortfolioPlanError("Something is there twice.")
        if wish.end < wish.start:
            raise PortfolioPlanError("The time ends before it starts.")
        if not isfinite(wish.cost_rate) or not 0 <= wish.cost_rate <= _MOVE:
            raise PortfolioPlanError("The cost rate must be between 0% and 10%.")
        if wish.total is not None and wish.total > self._limits.total:
            raise PortfolioPlanError(
                f"Your limits allow {self._limits.total:.0%} of the money, not {wish.total:.0%}."
            )
        return self._limits if wish.total is None else Limits(self._limits.each, wish.total)

    async def get(self, plan_id: UUID) -> Plan:
        found = await self._plans.get(plan_id)
        if found is None:
            raise PortfolioPlanError("This plan does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self, limit: int = 50) -> list[Plan]:
        return await self._plans.newest(limit)
