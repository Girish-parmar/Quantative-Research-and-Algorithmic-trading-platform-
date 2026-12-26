import asyncio
import logging
from datetime import timedelta

import pytest

from quantdesk.apps.scheduler import Job, run_jobs

FAST = timedelta(milliseconds=5)


async def test_a_failing_or_stuck_job_does_not_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    counts = {"good": 0, "bad": 0, "stuck": 0}

    async def good() -> None:
        counts["good"] += 1

    async def bad() -> None:
        counts["bad"] += 1
        raise ValueError("broken")

    async def stuck() -> None:
        counts["stuck"] += 1
        await asyncio.sleep(60)

    jobs = [Job("good", FAST, good), Job("bad", FAST, bad), Job("stuck", FAST, stuck, limit=FAST)]
    with caplog.at_level(logging.ERROR):
        async with run_jobs(jobs):
            await asyncio.sleep(0.3)
    assert min(counts.values()) >= 3
    assert {record.name for record in caplog.records} == {"quantdesk.apps.scheduler"}
    after = dict(counts)
    await asyncio.sleep(0.05)
    assert counts == after


async def test_a_job_can_wait_before_its_first_run() -> None:
    runs = {"now": 0, "later": 0}

    async def count(name: str) -> None:
        runs[name] += 1

    late = Job("later", FAST, lambda: count("later"), first_after=timedelta(seconds=30))
    async with run_jobs([Job("now", FAST, lambda: count("now")), late]):
        await asyncio.sleep(0.05)
    assert runs["now"] > 0
    assert runs["later"] == 0


async def test_a_job_without_a_limit_is_not_stopped() -> None:
    done = asyncio.Event()

    async def long() -> None:
        await asyncio.sleep(3 * FAST.total_seconds())
        done.set()

    async with run_jobs([Job("long", FAST, long, limit=None)]), asyncio.timeout(5):
        await done.wait()
