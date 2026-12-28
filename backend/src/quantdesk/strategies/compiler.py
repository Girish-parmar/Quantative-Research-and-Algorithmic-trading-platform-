"""Checks a strategy completely and turns it into rules that can run."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from quantdesk.core.errors import AppError
from quantdesk.indicators.ports import IndicatorReader
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.instruments.ports import InstrumentReader
from quantdesk.scanner.conditions import (
    Condition,
    ConditionEngine,
    IndicatorValue,
    MeasureValue,
    Number,
    bind,
    operands,
    parse,
    to_json,
)
from quantdesk.scanner.ports import MeasureReader
from quantdesk.sizing.models import Method
from quantdesk.sizing.service import read_method
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.evaluator import OF_POSITION, OF_STRATEGY, OwnMeasures
from quantdesk.strategies.models import Ready, ReadyAdjustment, ReadySet
from quantdesk.strategies.schema import Document, OptionLeg, RuleSet, Values, read


class Compiler:
    def __init__(
        self, indicators: IndicatorReader, measures: MeasureReader, instruments: InstrumentReader
    ) -> None:
        self._engine = ConditionEngine(indicators, OwnMeasures(measures))
        self._instruments = instruments

    @property
    def measure_names(self) -> frozenset[str]:
        return self._engine.measure_names

    async def fix(self, document: Document, as_of: datetime) -> tuple[Document, tuple[UUID, ...]]:
        """Find the instruments, and write down the version of every indicator."""
        items = [await self._find(symbol, as_of) for symbol in document.universe]
        self._check_legs(document, items)
        values = document.space.check({})
        self._check_parameters(document)
        data = document.model_dump(mode="json", exclude_none=True)
        for part, place, where in _conditions(document):
            fixed = await self._checked(part, values, where)
            _put(data, place, to_json(fixed))
        found = read(data)
        ids = tuple(item.id for item in items)
        await self.compile(found, ids, {})
        return found, ids

    async def compile(
        self, document: Document, instrument_ids: Sequence[UUID], given: Mapping[str, object]
    ) -> Ready:
        values = document.space.check(given)
        universal = None
        if document.universal_exit is not None:
            universal = await self._ready(document.universal_exit, values, "universal_exit")
            _check_universal(universal, len(document.universe))
        sets = tuple([await self._set(item, values) for item in document.sets])
        return Ready(document, tuple(instrument_ids), values, sets, universal)

    async def _set(self, item: RuleSet, values: Values) -> ReadySet:
        entry = await self._ready(item.entry, values, f"{item.id}.entry")
        if _own(entry) & OF_POSITION:
            raise StrategyError(f"{item.id}.entry: there is no position yet, so it cannot be measured.")
        adjustments = [
            ReadyAdjustment(rule, await self._ready(rule.when, values, f"{item.id}.{rule.id}"))
            for rule in item.adjustments
        ]
        return ReadySet(
            item,
            entry,
            await self._ready(item.exit, values, f"{item.id}.exit"),
            tuple(adjustments),
            _sizing(item, values),
        )

    async def _ready(self, data: object, values: Values, where: str) -> Condition:
        return await self._engine.prepare(bind(await self._checked(data, values, where), values))

    async def _checked(self, data: object, values: Values, where: str) -> Condition:
        try:
            return await self._engine.fix(parse(data), values)
        except AppError as error:
            raise StrategyError(f"{where}: {error.message}") from error

    async def _find(self, symbol: str, as_of: datetime) -> Instrument:
        try:
            return await self._instruments.from_symbol(Source.OWN, symbol, as_of)
        except AppError as error:
            raise StrategyError(f"universe: {symbol} is not known.") from error

    @staticmethod
    def _check_legs(document: Document, items: Sequence[Instrument]) -> None:
        kinds = {item.kind for item in items}
        if kinds - {Kind.SHARE, Kind.ETF, Kind.FUTURE}:
            raise StrategyError("universe: name the share. The options on it are chosen by the legs.")
        for rule in document.sets:
            for leg in rule.legs:
                wanted = {Kind.FUTURE} if leg.kind == "future" else {Kind.SHARE, Kind.ETF}
                if not kinds <= (wanted | ({Kind.FUTURE} if isinstance(leg, OptionLeg) else set())):
                    raise StrategyError(f"{rule.id}.legs: '{leg.kind}' does not fit every symbol.")

    @staticmethod
    def _check_parameters(document: Document) -> None:
        """A parameter that nothing uses would be optimized for nothing."""
        used = {name for part, _, _ in _conditions(document) for name in _names(parse(part))}
        used |= {
            value[1:]
            for item in document.sets
            for value in item.sizing.values()
            if isinstance(value, str) and value.startswith("$")
        }
        unused = sorted(set(document.parameters) - used)
        if unused:
            raise StrategyError(f"parameters: {', '.join(unused)} is not used anywhere.")


type _Place = tuple[str | int, ...]


def _conditions(document: Document) -> list[tuple[dict[str, object], _Place, str]]:
    found: list[tuple[dict[str, object], _Place, str]] = []
    if document.universal_exit is not None:
        found.append((document.universal_exit, ("universal_exit",), "universal_exit"))
    for index, item in enumerate(document.sets):
        found.append((item.entry, ("sets", index, "entry"), f"{item.id}.entry"))
        found.append((item.exit, ("sets", index, "exit"), f"{item.id}.exit"))
        for number, rule in enumerate(item.adjustments):
            place = ("sets", index, "adjustments", number, "when")
            found.append((rule.when, place, f"{item.id}.{rule.id}"))
    return found


def _put(data: object, place: _Place, value: object) -> None:
    for key in place[:-1]:
        data = data[key]  # type: ignore[index]
    data[place[-1]] = value  # type: ignore[index]


def _names(condition: Condition) -> set[str]:
    found: set[str] = set()
    for item in operands(condition):
        texts: list[object] = [item.value] if isinstance(item, Number) else []
        if isinstance(item, IndicatorValue):
            texts = [value for _, value in item.parameters]
        found |= {text[1:] for text in texts if isinstance(text, str) and text.startswith("$")}
    return found


def _own(condition: Condition) -> set[str]:
    return {item.name for item in operands(condition) if isinstance(item, MeasureValue)}


def _check_universal(condition: Condition, symbols: int) -> None:
    if _own(condition) & OF_POSITION:
        raise StrategyError("universal_exit: it looks at the whole strategy, not at one position.")
    others = [
        item
        for item in operands(condition)
        if not isinstance(item, Number) and not (isinstance(item, MeasureValue) and item.name in OF_STRATEGY)
    ]
    if others and symbols > 1:
        raise StrategyError(
            "universal_exit: with several symbols it can use only strategy_loss_pct and strategy_profit_pct."
        )


def _sizing(item: RuleSet, values: Values) -> Method:
    given: dict[str, object] = {}
    for name, value in item.sizing.items():
        if isinstance(value, str) and value.startswith("$"):
            if value[1:] not in values:
                raise StrategyError(f"{item.id}.sizing: the parameter {value[1:]} has no value.")
            given[name] = values[value[1:]]
        else:
            given[name] = value
    try:
        return read_method(given)
    except AppError as error:
        raise StrategyError(f"{item.id}.sizing: {error.message}") from error


def stop_distance(item: RuleSet, price: Decimal) -> Decimal | None:
    """How far the price may move against an entry before the stop closes it."""
    return None if item.stop_loss_pct is None else price * item.stop_loss_pct
