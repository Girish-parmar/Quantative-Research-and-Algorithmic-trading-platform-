"""Live prices and bars. Start it with: python -m quantdesk.apps.marketdata"""

from datetime import timedelta
from functools import partial

from quantdesk.apps.scheduler import Job, common_jobs, start
from quantdesk.apps.wiring import Container

_PAUSE = timedelta(seconds=5)


def marketdata_jobs(container: Container) -> list[Job]:
    jobs = common_jobs(container, "marketdata")
    # It reconnects by itself, so it has no limit. The job starts it again if it ever ends.
    jobs.append(Job("live prices", _PAUSE, partial(live_prices, container), limit=None))
    return jobs


async def live_prices(container: Container) -> None:
    """Prices come from the connected Alpaca account. Until there is one, this waits."""
    if await container.alpaca_login.account() is not None:
        await container.livedata.run(container.price_source)


if __name__ == "__main__":
    start("marketdata", marketdata_jobs)
