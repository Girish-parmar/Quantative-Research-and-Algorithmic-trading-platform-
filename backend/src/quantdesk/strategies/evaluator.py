"""Decides what a strategy wants to do now, from what is known now. It changes nothing by itself."""

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from quantdesk.indicators.ports import IndicatorReader
from quantdesk.scanner.conditions import Answer, Condition, ConditionEngine, MeasureValue, View
from quantdesk.scanner.ports import MeasureReader
from quantdesk.strategies.adjustments import may_fire
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.models import (
    ChosenContract,
    Emergency,
    Holding,
    Moment,
    OptionQuote,
    Outcome,
    Past,
    Ready,
    ReadySet,
    Step,
    StepKind,
)
from quantdesk.strategies.ports import EventDates
from quantdesk.strategies.schema import EventRule, OptionLeg, Reduce
from quantdesk.volatility.models import Measure, Quality

_NEW_YORK = ZoneInfo("America/New_York")
OF_POSITION = frozenset({"position_loss_pct", "position_profit_pct", "days_held", "days_to_expiry"})
OF_STRATEGY = frozenset({"strategy_loss_pct", "strategy_profit_pct"})


def day_in_new_york(moment: datetime) -> date:
    return moment.astimezone(_NEW_YORK).date()


class OwnMeasures:
    """Adds what the strategy knows of itself to the measures of the analytics."""

    def __init__(
        self, others: MeasureReader, moment: Moment | None = None, held: Holding | None = None
    ) -> None:
        self._others = others
        self._moment = moment
        self._held = held

    @property
    def names(self) -> frozenset[str]:
        return self._others.names | OF_POSITION | OF_STRATEGY

    async def read(
        self, instrument_id: UUID, wanted: Collection[MeasureValue], view: View
    ) -> dict[MeasureValue, Measure]:
        own = {item for item in wanted if item.name in OF_POSITION | OF_STRATEGY}
        found = {item: self._own(item.name, view.as_of) for item in own}
        rest = [item for item in wanted if item not in own]
        if rest:
            found |= await self._others.read(instrument_id, rest, view)
        return found

    def _own(self, name: str, as_of: datetime) -> Measure:
        value = self._value(name)
        if value is None:
            return Measure.missing(name, as_of, f"{name} is not known")
        return Measure(name, float(value), None, as_of, as_of, "strategy", 1, Quality.GOOD)

    def _value(self, name: str) -> Decimal | int | None:
        held, moment = self._held, self._moment
        if moment is None:
            return None
        if name in OF_STRATEGY:
            return _part(moment.result, loss=name == "strategy_loss_pct")
        if held is None:
            return None
        today = day_in_new_york(moment.as_of)
        if name == "days_held":
            return (today - day_in_new_york(held.opened_at)).days
        if name == "days_to_expiry":
            return None if held.expiry is None else (held.expiry - today).days
        return _part(held.result, loss=name == "position_loss_pct")


def _part(result: Decimal | None, *, loss: bool) -> Decimal | None:
    """A loss is a number above zero. In profit the loss is zero, and the other way round."""
    if result is None:
        return None
    return max(-result if loss else result, Decimal(0))


class Evaluator:
    """The order is always: emergency, universal exit, exit, adjustment, entry. One of them acts."""

    def __init__(self, indicators: IndicatorReader, measures: MeasureReader, events: EventDates) -> None:
        self._indicators = indicators
        self._measures = measures
        self._events = events

    async def bars_needed(self, ready: Ready) -> int:
        engine = self._engine(None, None)
        conditions = [ready.universal_exit] if ready.universal_exit else []
        for item in ready.sets:
            conditions += [item.entry, item.exit, *(rule.when for rule in item.adjustments)]
        return max([await engine.bars_needed(condition) for condition in conditions])

    async def decide(self, ready: Ready, moment: Moment, views: Sequence[View], past: Past) -> Outcome:
        by_id = {view.instrument_id: view for view in views}
        if set(by_id) != set(ready.instrument_ids) or any(v.as_of != moment.as_of for v in views):
            raise StrategyError("The prices do not belong to this strategy and this moment.")
        if moment.emergency >= Emergency.FLATTEN:
            return Outcome((), ("The emergency module closes everything. The strategy does nothing.",))
        if moment.leave:
            leaving = [
                _leave(StepKind.EXIT, h, None, moment.leave, past) for h in moment.holdings if not h.busy
            ]
            return Outcome(tuple(leaving), ())
        notes: list[str] = []
        everything = await self._universal(ready, moment, views[0], notes)
        if everything is not None and everything.met:
            steps = [
                _leave(StepKind.UNIVERSAL_EXIT, item, everything, "universal exit", past)
                for item in moment.holdings
                if not item.busy
            ]
            return Outcome(tuple(steps), tuple(notes))
        steps = []
        for item in moment.holdings:
            if not item.busy:
                found = await self._manage(ready, moment, item, by_id, past, notes)
                steps += [found] if found else []
        if everything is not None and everything.met is None:
            notes.append("No new entries, because the universal exit cannot be checked.")
        elif moment.emergency is not Emergency.NONE:
            notes.append("No new entries during an emergency.")
        else:
            steps += await self._entries(ready, moment, by_id, past, notes)
        return Outcome(tuple(steps), tuple(notes))

    def _engine(self, moment: Moment | None, held: Holding | None) -> ConditionEngine:
        return ConditionEngine(self._indicators, OwnMeasures(self._measures, moment, held))

    async def _ask(
        self,
        condition: Condition,
        moment: Moment,
        held: Holding | None,
        view: View,
        name: str,
        notes: list[str],
    ) -> Answer:
        (answer,) = await self._engine(moment, held).answer(condition, [view])
        if answer.met is None:
            notes.append(f"{name} is not known: {answer.reason}.")
        return answer

    async def _universal(self, ready: Ready, moment: Moment, view: View, notes: list[str]) -> Answer | None:
        if ready.universal_exit is None:
            return None
        return await self._ask(ready.universal_exit, moment, None, view, "The universal exit", notes)

    # ---- open positions ----

    async def _manage(
        self,
        ready: Ready,
        moment: Moment,
        held: Holding,
        views: Mapping[UUID, View],
        past: Past,
        notes: list[str],
    ) -> Step | None:
        rules = next((item for item in ready.sets if item.rule.id == held.set_id), None)
        view = views.get(held.instrument_id)
        if rules is None or view is None:
            raise StrategyError("A position does not belong to this strategy.")
        stop = rules.rule.stop_loss_pct
        if stop is not None and held.result is not None and -held.result >= stop:
            return _leave(StepKind.EXIT, held, None, "stop loss", past)
        leaving = await self._ask(rules.exit, moment, held, view, f"The exit of {held.set_id}", notes)
        if leaving.met:
            return _leave(StepKind.EXIT, held, leaving, "exit rule", past)
        for event in ready.document.events:
            if event.action == "exit_before" and await self._is_near(event, held.instrument_id, moment.as_of):
                return _leave(StepKind.EXIT, held, None, f"before the event: {event.type}", past)
        for rule in rules.adjustments:
            fired = past.adjustments.get((held.entry_id, rule.rule.id))
            if not may_fire(rule.rule, fired, moment.as_of):
                continue
            if moment.emergency is not Emergency.NONE and not isinstance(rule.rule.action, Reduce):
                continue
            answer = await self._ask(rule.when, moment, held, view, f"The adjustment {rule.rule.id}", notes)
            if answer.met:
                number = fired.count + 1 if fired else 1
                return _step(StepKind.ADJUSTMENT, held, answer, "adjustment", number, rule.rule.id)
        return None

    # ---- new positions ----

    async def _entries(
        self, ready: Ready, moment: Moment, views: Mapping[UUID, View], past: Past, notes: list[str]
    ) -> list[Step]:
        room = ready.document.limits.max_entries_per_day - past.entries_today
        steps: list[Step] = []
        taken = {(item.set_id, item.instrument_id) for item in moment.holdings} | moment.entering
        if moment.without_price:
            notes.append(f"No new entries in {len(moment.without_price)} instruments without a fresh price.")
        for rules in ready.sets:
            free = [
                views[i]
                for i in ready.instrument_ids
                if (rules.rule.id, i) not in taken and i not in moment.without_price
            ]
            if not free:
                continue
            for answer in await self._engine(moment, None).answer(rules.entry, free):
                name = f"The entry of {rules.rule.id}"
                if answer.met is None:
                    notes.append(f"{name} is not known: {answer.reason}.")
                if not answer.met or not await self._may_enter(
                    rules, answer, ready, moment, views, past, notes
                ):
                    continue
                if len(steps) >= room:
                    notes.append(f"{name} was stopped: there were enough entries today.")
                    continue
                steps.append(
                    Step(
                        StepKind.ENTRY, rules.rule.id, answer.instrument_id, None,
                        reason="entry rule", checks=answer.checks, bar_time=answer.bar_time,
                    )
                )  # fmt: skip
        return steps

    async def _may_enter(
        self,
        rules: ReadySet,
        answer: Answer,
        ready: Ready,
        moment: Moment,
        views: Mapping[UUID, View],
        past: Past,
        notes: list[str],
    ) -> bool:
        key, name = answer.instrument_id, f"The entry of {rules.rule.id}"
        if (rules.rule.id, key, answer.bar_time) in past.entry_bars:
            return False  # the same bar never opens two positions
        for event in ready.document.events:
            if await self._is_near(event, key, moment.as_of) is not False:
                notes.append(f"{name} was stopped by the event rule for {event.type}.")
                return False
        # An exit that is already true would close the position at once, and then open it again.
        (leaving,) = await self._engine(moment, None).answer(rules.exit, [views[key]])
        if leaving.met:
            notes.append(f"{name} was stopped: its exit is already true.")
        return not leaving.met

    async def _is_near(self, rule: EventRule, instrument_id: UUID, as_of: datetime) -> bool | None:
        """None if the date is not known."""
        found = await self._events.next(instrument_id, rule.type, as_of)
        if isinstance(found, datetime):
            return day_in_new_york(found) - day_in_new_york(as_of) <= timedelta(days=rule.days)
        return None if found == "unknown" else False


def _leave(kind: StepKind, held: Holding, answer: Answer | None, reason: str, past: Past) -> Step:
    return _step(kind, held, answer, reason, past.exits.get(held.entry_id, 0) + 1)


def _step(
    kind: StepKind, held: Holding, answer: Answer | None, reason: str, number: int, adjustment: str = ""
) -> Step:
    return Step(
        kind,
        held.set_id,
        held.instrument_id,
        held.entry_id,
        adjustment,
        reason,
        answer.checks if answer else (),
        answer.bar_time if answer else None,
        number,
    )


# ---- choosing options ----


def choose(
    legs: Sequence[OptionLeg], quotes: Sequence[OptionQuote], as_of: datetime
) -> tuple[ChosenContract, ...]:
    """One contract for each leg. Refuse if none fits; nothing outside the rule is ever taken."""
    today = day_in_new_york(as_of)
    chosen = []
    for leg in legs:
        fitting = []
        for quote in quotes:
            days, wanted = (quote.expiry - today).days, leg.days_to_expiry
            if quote.right != leg.right or not wanted.min <= days <= wanted.max:
                continue
            if (
                quote.delta is None
                or quote.bid is None
                or quote.ask is None
                or not 0 < quote.bid <= quote.ask
            ):
                continue
            middle = Decimal(wanted.min + wanted.max) / 2
            place = (abs(abs(quote.delta) - leg.delta), abs(days - middle), quote.expiry, quote.strike)
            contract = ChosenContract(
                quote.instrument_id, leg.side, leg.ratio, quote.bid, quote.ask, quote.delta
            )
            fitting.append((place, contract))
        if not fitting:
            raise StrategyError(f"No {leg.right} fits the rule for days and delta, with a bid and an ask.")
        chosen.append(min(fitting, key=lambda item: item[0])[1])
    if len({item.instrument_id for item in chosen}) != len(chosen):
        raise StrategyError("Two legs chose the same contract.")
    return tuple(chosen)
