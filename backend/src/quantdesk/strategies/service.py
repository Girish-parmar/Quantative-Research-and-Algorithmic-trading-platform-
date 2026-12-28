"""Save strategies, change their state, and work out what one wants to do now."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from quantdesk.core.clock import Clock
from quantdesk.core.database import Database
from quantdesk.core.domain import Mode
from quantdesk.core.errors import AppError, ErrorCode
from quantdesk.core.ids import new_id
from quantdesk.scanner.ports import BarReader
from quantdesk.strategies.compiler import Compiler
from quantdesk.strategies.errors import StrategyError
from quantdesk.strategies.evaluator import Evaluator, choose
from quantdesk.strategies.lifecycle import NEEDS_EVIDENCE, State, StateChange, check_move
from quantdesk.strategies.models import (
    Action,
    ChosenContract,
    Deployment,
    Emergency,
    Moment,
    Ready,
    Run,
    Stage,
    Step,
    StepKind,
    Version,
)
from quantdesk.strategies.ports import ActionLog, Evidence, OptionQuotes
from quantdesk.strategies.python_api import CodeStore, PythonStrategy, to_document
from quantdesk.strategies.repository import StrategyRepository
from quantdesk.strategies.schema import OptionLeg, Roll, read

_RUNS = frozenset({State.PAPER, State.AWAITING_APPROVAL})
_ONLY_EXITS = frozenset({State.PAUSED, State.RETIRED})
_NEXT_STAGE = {
    Stage.RUNNING: {Stage.PAUSED, Stage.CLOSING},
    Stage.PAUSED: {Stage.RUNNING, Stage.CLOSING},
    Stage.CLOSING: {Stage.STOPPED},
    Stage.STOPPED: set[Stage](),
}


class StrategyRunner:
    """One step of a strategy. Backtest, replay and paper use this same class."""

    def __init__(self, evaluator: Evaluator, bars: BarReader, options: OptionQuotes, log: ActionLog) -> None:
        self._evaluator = evaluator
        self._bars = bars
        self._options = options
        self._log = log

    async def step(
        self, run: Run, ready: Ready, moment: Moment
    ) -> tuple[tuple[Action, ...], tuple[str, ...]]:
        """The steps that were saved now, and notes. A step that was saved before is not given again."""
        data = ready.document.data
        views = await self._bars.recent(
            ready.instrument_ids,
            ready.timeframe,
            data.source,
            data.prices,
            await self._evaluator.bars_needed(ready),
            as_of=moment.as_of,
        )
        past = await self._log.past(run, moment.as_of)
        outcome = await self._evaluator.decide(ready, moment, views, past)
        actions, notes = [], list(outcome.notes)
        for step in outcome.steps:
            try:
                contracts = await self._contracts(ready, step, moment)
            except AppError as error:
                notes.append(f"{step.set_id}: {error.message}")
                continue
            most = ready.document.limits.max_entries_per_day
            action = await self._log.add(run, step, contracts, moment.as_of, most)
            if action is not None:
                actions.append(action)
        return tuple(actions), tuple(notes)

    async def _contracts(self, ready: Ready, step: Step, moment: Moment) -> tuple[ChosenContract, ...]:
        """New options are needed for an entry and for a roll."""
        rule = next(item.rule for item in ready.sets if item.rule.id == step.set_id)
        legs = [leg for leg in rule.legs if isinstance(leg, OptionLeg)]
        rolls = {item.id for item in rule.adjustments if isinstance(item.action, Roll)}
        opens = step.kind is StepKind.ENTRY or step.adjustment_id in rolls
        if not legs or not opens:
            return ()
        quotes = await self._options.quotes(step.instrument_id, moment.as_of)
        return choose(legs, quotes, moment.as_of)


@dataclass(frozen=True, slots=True)
class Saved:
    version: Version
    is_new: bool


class StrategyService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        compiler: Compiler,
        runner: StrategyRunner,
        code: CodeStore,
        evidence: Evidence,
    ) -> None:
        self._database = database
        self._clock = clock
        self._code = code
        self._evidence = evidence
        self.compiler = compiler
        self.runner = runner

    # ---- versions ----

    async def check(self, data: object) -> None:
        """Raise a StrategyError that names every mistake, and save nothing."""
        await self.compiler.fix(read(data), self._clock.now())

    async def save(self, data: object, *, by: UUID) -> Saved:
        """A change is always a new version. The versions before it stay as they are."""
        now = self._clock.now()
        document, instrument_ids = await self.compiler.fix(read(data), now)
        async with self._database.transaction() as session:
            repository = StrategyRepository(session)
            version_id, is_new = await repository.add(document, instrument_ids, by, now)
            return Saved(await self._get(repository, version_id), is_new)

    async def save_python(self, strategy: PythonStrategy, *, by: UUID) -> Saved:
        document = await to_document(strategy, self._code, by=by)
        return await self.save(document.model_dump(mode="json", exclude_none=True), by=by)

    async def get(self, version_id: UUID) -> Version:
        async with self._database.transaction() as session:
            return await self._get(StrategyRepository(session), version_id)

    @staticmethod
    async def _get(repository: StrategyRepository, version_id: UUID) -> Version:
        found = await repository.get(version_id)
        if found is None:
            raise StrategyError("This strategy version does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
        return found

    async def newest(self) -> list[Version]:
        async with self._database.transaction() as session:
            return await StrategyRepository(session).newest()

    async def versions_of(self, strategy_id: UUID) -> list[Version]:
        async with self._database.transaction() as session:
            return await StrategyRepository(session).versions_of(strategy_id)

    # ---- approval states ----

    async def states(self, version_id: UUID) -> list[StateChange]:
        async with self._database.transaction() as session:
            await self._get(StrategyRepository(session), version_id)
            return await StrategyRepository(session).states(version_id)

    async def move(
        self, version_id: UUID, new: State, *, by: UUID, reason: str, evidence_id: UUID | None = None
    ) -> StateChange:
        async with self._database.transaction() as session:
            repository = StrategyRepository(session)
            await repository.lock(str(version_id))
            now = (await self._get(repository, version_id)).state
            check_move(now, new, reason)
            if new in NEEDS_EVIDENCE and (
                evidence_id is None or not await self._evidence.shows(version_id, new, evidence_id)
            ):
                raise StrategyError(
                    f"No saved test result shows that this version is '{new}'.",
                    code=ErrorCode.INPUT_WRONG_STATE,
                )
            number = len(await repository.states(version_id)) + 1
            change = StateChange(version_id, number, new, by, self._clock.now(), reason.strip(), evidence_id)
            await repository.add_state(change)
            return change

    # ---- acting ----

    async def ready(self, version_id: UUID, values: Mapping[str, object]) -> Ready:
        version = await self.get(version_id)
        return await self.compiler.compile(version.document, version.instrument_ids, values)

    async def deploy(
        self,
        version_id: UUID,
        account_id: UUID,
        capital: Decimal,
        values: Mapping[str, object],
        *,
        by: UUID,
        key: str,
    ) -> Deployment:
        """Let an approved version trade on a paper account. The same key never makes a second one."""
        version = await self.get(version_id)
        if version.state not in _RUNS:
            raise StrategyError(
                f"A version that is '{version.state}' cannot trade.", code=ErrorCode.INPUT_WRONG_STATE
            )
        await self.compiler.compile(version.document, version.instrument_ids, values)
        if not await self._evidence.covers(version_id, values):
            raise StrategyError(
                "These values did not pass the final test. Use the ones that did.",
                code=ErrorCode.INPUT_WRONG_STATE,
            )
        now = self._clock.now()
        new = Deployment(
            new_id(),
            version_id,
            account_id,
            Mode.PAPER,
            capital,
            dict(values),
            Stage.RUNNING,
            "",
            by,
            now,
            now,
        )
        try:
            async with self._database.transaction() as session:
                saved = await StrategyRepository(session).deploy(new, key)
        except IntegrityError:
            raise StrategyError(
                "This version already trades on this account, or the account does not exist.",
                code=ErrorCode.INPUT_WRONG_STATE,
            ) from None
        if (saved.version_id, saved.account_id, saved.capital) != (version_id, account_id, capital):
            raise StrategyError("This key was already used for something else.")
        return saved

    async def deployments(self, account_id: UUID, *, active: bool = False) -> list[Deployment]:
        async with self._database.transaction() as session:
            found = await StrategyRepository(session).deployments(account_id)
        return [item for item in found if not active or item.stage is not Stage.STOPPED]

    async def set_stage(self, deployment_id: UUID, new: Stage, reason: str) -> Deployment:
        async with self._database.transaction() as session:
            repository = StrategyRepository(session)
            old = await repository.deployment(deployment_id)
            if old is None:
                raise StrategyError("This does not exist.", code=ErrorCode.INPUT_NOT_FOUND)
            if new is old.stage:
                return old
            if new not in _NEXT_STAGE[old.stage]:
                raise StrategyError(
                    f"What is '{old.stage}' cannot become '{new}'.", code=ErrorCode.INPUT_WRONG_STATE
                )
            changed = replace(old, stage=new, reason=reason, changed_at=self._clock.now())
            await repository.save_stage(changed)
            return changed

    async def step(
        self, run: Run, moment: Moment, values: Mapping[str, object] | None = None
    ) -> tuple[tuple[Action, ...], tuple[str, ...]]:
        """What an approved version wants to do on a paper account. Every step still has to pass risk."""
        if run.mode is not Mode.PAPER:
            raise StrategyError("Only paper trading is possible here.", code=ErrorCode.INPUT_WRONG_STATE)
        version = await self.get(run.version_id)
        if version.state in _ONLY_EXITS:
            moment = replace(moment, emergency=max(moment.emergency, Emergency.PAUSED))
        elif version.state not in _RUNS:
            raise StrategyError(
                f"A version that is '{version.state}' cannot trade.", code=ErrorCode.INPUT_WRONG_STATE
            )
        ready = await self.ready(run.version_id, values or {})
        return await self.runner.step(run, ready, moment)
