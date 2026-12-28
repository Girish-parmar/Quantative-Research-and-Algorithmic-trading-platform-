"""Trading. Start it with: python -m quantdesk.apps.trader

This process starts one more for each connected broker account, and starts it again if it ends or hangs.
With the ID of an account behind the command it trades for that account only.
"""

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import aclosing
from datetime import timedelta
from typing import Any
from uuid import UUID

from quantdesk.apps.scheduler import Job, common_jobs, prepare, run
from quantdesk.apps.wiring import Container, Program
from quantdesk.brokers.adapters.simulated import SimulatedBroker
from quantdesk.brokers.ports import BrokerPort
from quantdesk.core.domain import Quote
from quantdesk.core.errors import ErrorCode, SystemProblem
from quantdesk.emergency.models import Level
from quantdesk.livedata.models import PriceStatus

_LOGGER = logging.getLogger(__name__)
_SECOND = timedelta(seconds=1)
_LONGEST_WAIT = 60
_SILENT = 30 * _SECOND
"""A trading process that gives no sign for this long hangs."""
_STOP_SECONDS = 10
type Sleep = Callable[[float], Awaitable[None]]


def name_of(account_id: UUID) -> str:
    return f"trader/{account_id}"


class Trader:
    """One account. Messages of the broker come in at any time; everything else happens in turns."""

    def __init__(self, container: Container, account_id: UUID, sleep: Sleep = asyncio.sleep) -> None:
        self._container = container
        self._account_id = account_id
        self._sleep = sleep
        self._one = asyncio.Lock()
        """The comparison with the broker and a turn never run together."""
        self._compared = False

    async def turn(self) -> None:
        """At a start the records are always compared first, however new the last comparison is."""
        async with self._one:
            await self._show_prices()
            if not self._compared:
                await self._container.orders.reconcile(self._account_id)
                self._compared = True
            if await self._container.emergency.level(self._account_id) >= Level.CANCEL:
                await self._container.orders.cancel_entries(self._account_id)  # the watchdog does it too
            await self._container.engine.cycle(self._account_id)

    async def listen(self) -> None:
        """Until it is cancelled. A lost connection stops new entries; exits go on."""
        failures = 0
        while True:
            try:
                if await self._listen_once():
                    failures = 0
            except Exception:
                _LOGGER.exception("trader.connection_lost")
            await self._container.orders.lost(self._account_id, "The connection to the broker was lost.")
            await self._sleep(min(2**failures, _LONGEST_WAIT))
            failures = min(failures + 1, 10)

    async def _listen_once(self) -> bool:
        """True if there was a connection."""
        broker = await self._container.brokers.of(self._account_id)
        heard = False
        async with aclosing(broker.updates(self._account_id)) as updates:
            async for update in updates:
                if update is not None:
                    await self._container.orders.handle(self._account_id, update)
                elif not heard:
                    heard = True
                    async with self._one:
                        await self._container.orders.reconcile(self._account_id)
                        self._compared = True
        return heard

    async def _show_prices(self) -> None:
        await show_prices(self._container, await self._container.brokers.of(self._account_id))


async def show_prices(container: Container, broker: BrokerPort) -> None:
    """The simulated broker fills orders at the live prices. A real one has its own."""
    if not isinstance(broker, SimulatedBroker):
        return
    for item in await container.livedata.prices():
        price = item.price
        if price is None or item.status is not PriceStatus.FRESH:
            continue
        await broker.on_quote(
            Quote(
                item.instrument_id, price.bid, price.ask, price.bid_size, price.ask_size,
                price.priced_at, price.priced_at,
            )
        )  # fmt: skip


def account_jobs(container: Container, trader: Trader, account_id: UUID) -> list[Job]:
    operations = container.operations
    return [
        Job("beat", 10 * _SECOND, lambda: operations.beat(name_of(account_id))),
        Job("save errors", 5 * _SECOND, operations.save_errors),
        Job("listen", _SECOND, trader.listen, limit=None),
        Job("trade", _SECOND, trader.turn, limit=120 * _SECOND),
    ]


async def trade(container: Container, account_id: UUID) -> None:
    """Refuses to start if this account is traded already. Ends if it cannot prove that it is alone."""
    name = name_of(account_id)
    try:
        async with container.database.only_one(name) as still_mine:
            jobs = account_jobs(container, Trader(container, account_id), account_id)
            await _until_one_ends(run(container, jobs, name), _until_lost(still_mine))
    finally:
        await container.close()


async def _until_one_ends(*work: Coroutine[Any, Any, None]) -> None:
    tasks = [asyncio.create_task(item) for item in work]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for problem in results:
        if isinstance(problem, Exception):
            raise problem


async def _until_lost(still_mine: Callable[[], Awaitable[None]]) -> None:
    while True:
        await still_mine()
        await asyncio.sleep(1)


# ---- the process that starts the others ----


class Supervisor:
    def __init__(self, container: Container, command: tuple[str, ...] = ()) -> None:
        self._container = container
        self._command = command or (sys.executable, "-m", "quantdesk.apps.trader")
        self.running: dict[UUID, asyncio.subprocess.Process] = {}

    async def look(self) -> None:
        """One process for each connected account, never two."""
        wanted = {item.account_id for item in await self._container.brokers.connections() if not item.locked}
        for account_id in self.running.keys() - wanted:
            await self._stop(account_id)
        for account_id in sorted(wanted):
            process = self.running.get(account_id)
            if process is not None and process.returncode is None:
                if not await self._hangs(account_id):
                    continue
                await self._stop(account_id)
                self._tell(f"The trading process of the account {account_id} did not answer.")
            elif process is not None:
                self._tell(f"The trading process of the account {account_id} ended.")
            await self._container.operations.beat(name_of(account_id))  # its time begins now
            self.running[account_id] = await asyncio.create_subprocess_exec(*self._command, str(account_id))

    async def _hangs(self, account_id: UUID) -> bool:
        last = await self._container.operations.last_beat(name_of(account_id))
        return last is not None and self._container.clock.now() - last > _SILENT

    async def _stop(self, account_id: UUID) -> None:
        process = self.running.pop(account_id)
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), _STOP_SECONDS)
        except TimeoutError:
            process.kill()
            await process.wait()

    @staticmethod
    def _tell(text: str) -> None:
        problem = SystemProblem(f"{text} It was started again.", code=ErrorCode.PROCESS_STOPPED)
        _LOGGER.error("trader.restarted", exc_info=problem)

    async def close(self) -> None:
        await asyncio.gather(*(self._stop(account_id) for account_id in list(self.running)))


async def supervise(container: Container) -> None:
    supervisor = Supervisor(container)
    jobs = [*common_jobs(container, "trader"), Job("accounts", 2 * _SECOND, supervisor.look)]
    try:
        await run(container, jobs, "trader")
    finally:
        await supervisor.close()


def main(arguments: list[str]) -> None:
    accounts = [UUID(item) for item in arguments]
    container = prepare(Program.TRADER if accounts else Program.OTHER)
    asyncio.run(trade(container, accounts[0]) if accounts else supervise(container))


if __name__ == "__main__":
    main(sys.argv[1:])
