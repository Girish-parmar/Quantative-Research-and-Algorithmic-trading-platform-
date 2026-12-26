import asyncio
import itertools
from datetime import timedelta
from uuid import uuid4

import pytest

from quantdesk.core.clock import SimulatedClock
from quantdesk.core.database import Database
from quantdesk.settings.errors import SettingValueError
from quantdesk.settings.service import SettingsService

ANNA, BEN = uuid4(), uuid4()


@pytest.fixture
def service(database: Database, clock: SimulatedClock) -> SettingsService:
    return SettingsService(database, clock)


async def test_each_change_shows_who_when_old_and_new(
    service: SettingsService, clock: SimulatedClock
) -> None:
    first = clock.now()
    await service.change("orders.allow_market_orders", True, by=ANNA)
    clock.advance(timedelta(hours=1))
    await service.change("orders.allow_market_orders", False, by=BEN)
    history = await service.history("orders.allow_market_orders", user_id=ANNA)
    assert [(h.changed_by, h.changed_at, h.old_value, h.new_value) for h in history] == [
        (BEN, first + timedelta(hours=1), True, False),
        (ANNA, first, False, True),
    ]


async def test_personal_settings_belong_to_one_person(service: SettingsService) -> None:
    await service.change("display.currency", "INR", by=ANNA)
    assert await service.get("display.currency", ANNA) == "INR"
    assert await service.get("display.currency", BEN) == "USD"
    assert await service.history("display.currency", user_id=BEN) == []


async def test_a_bad_or_equal_value_changes_nothing(service: SettingsService) -> None:
    with pytest.raises(SettingValueError):
        await service.change("display.currency", "EUR", by=ANNA)
    await service.change("display.currency", "USD", by=ANNA)
    assert await service.history("display.currency", user_id=ANNA) == []


async def test_simultaneous_changes_leave_an_unbroken_history(service: SettingsService) -> None:
    values = [f"{hour:02}:00" for hour in range(10)]
    await asyncio.gather(*(service.change("notifications.quiet_start", v, by=ANNA) for v in values))
    history = (await service.history("notifications.quiet_start", user_id=ANNA))[::-1]
    for earlier, later in itertools.pairwise(history):
        assert later.old_value == earlier.new_value
    assert await service.get("notifications.quiet_start", ANNA) == history[-1].new_value


async def test_settings_survive_a_restart(database: Database, clock: SimulatedClock) -> None:
    await SettingsService(database, clock).change("display.currency", "INR", by=ANNA)
    values = await SettingsService(database, clock).all_for(ANNA)
    assert values["display.currency"] == "INR"
    assert values["orders.allow_market_orders"] is False
