"""Live prices and bars. Start it with: python -m quantdesk.apps.marketdata"""

from datetime import timedelta
from functools import partial

from quantdesk.apps.scheduler import Job, common_jobs, start
from quantdesk.apps.wiring import Container
from quantdesk.livedata.ports import PriceSource

_PAUSE = timedelta(seconds=5)


def marketdata_jobs(container: Container) -> list[Job]:
    jobs = common_jobs(container, "marketdata")
    source: PriceSource | None = container.price_source
    if source is not None:
        # It reconnects by itself, so it has no limit. The job starts it again if it ever ends.
        jobs.append(Job("live prices", _PAUSE, partial(container.livedata.run, source), limit=None))
    return jobs


if __name__ == "__main__":
    start("marketdata", marketdata_jobs)
