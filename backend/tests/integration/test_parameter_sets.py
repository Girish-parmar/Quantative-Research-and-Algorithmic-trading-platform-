import asyncio
from decimal import Decimal as D
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.database import Database
from quantdesk.parameters.errors import ParameterError
from quantdesk.parameters.models import Definition, ParameterType, Space
from quantdesk.parameters.service import ParameterService

SPACE = Space(
    (Definition("target", ParameterType.DECIMAL, D("0.10"), min=D("0.05"), max=D("0.30"), step=D("0.05")),)
)
STRATEGY, ANNA = uuid4(), uuid4()


@pytest.fixture
def service(database: Database, clock: SimulatedClock) -> ParameterService:
    return ParameterService(database, clock)


async def test_a_change_makes_a_new_version_and_keeps_the_old(service: ParameterService) -> None:
    first = await service.save(STRATEGY, "calm", SPACE, {}, by=ANNA)
    second = await service.save(STRATEGY, "calm", SPACE, {"target": "0.05"}, by=ANNA)
    assert (first.version, second.version) == (1, 2)
    assert await service.get(first.id) == first
    assert first.values == {"target": D("0.10")}
    assert [s.version for s in await service.versions(STRATEGY, "calm")] == [2, 1]


async def test_without_a_name_the_newest_of_each_set_is_listed(service: ParameterService) -> None:
    await service.save(STRATEGY, "calm", SPACE, {}, by=ANNA)
    calm = await service.save(STRATEGY, "calm", SPACE, {"target": "0.05"}, by=ANNA)
    wild = await service.save(STRATEGY, "wild", SPACE, {"target": "0.30"}, by=ANNA)
    await service.save(uuid4(), "other", SPACE, {}, by=ANNA)
    assert await service.newest(STRATEGY) == [calm, wild]


async def test_saving_the_same_values_makes_no_new_version(service: ParameterService) -> None:
    first = await service.save(STRATEGY, "calm", SPACE, {}, by=ANNA)
    assert await service.save(STRATEGY, "calm", SPACE, {"target": "0.1"}, by=ANNA) == first


async def test_a_bad_value_saves_nothing(service: ParameterService) -> None:
    with pytest.raises(ParameterError):
        await service.save(STRATEGY, "calm", SPACE, {"target": "0.5"}, by=ANNA)
    assert await service.versions(STRATEGY, "calm") == []


async def test_simultaneous_saves_get_different_versions(service: ParameterService) -> None:
    targets = ["0.05", "0.10", "0.15", "0.20", "0.25"]
    saved = await asyncio.gather(
        *(service.save(STRATEGY, "x", SPACE, {"target": target}, by=ANNA) for target in targets)
    )
    assert sorted(item.version for item in saved) == [1, 2, 3, 4, 5]


async def test_the_app_cannot_change_a_saved_version(database: Database) -> None:
    for command in ("update parameter_sets set name = 'x'", "delete from parameter_sets"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with database.transaction() as session:
                await session.execute(text(command))
