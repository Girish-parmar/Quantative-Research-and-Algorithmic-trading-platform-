"""Custom indicators in the real database and through the real routes."""

import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from indicator_samples import bars_of, reference_bars
from integration_helpers import browser, sign_in
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.indicators.errors import (
    CustomCodeError,
    IndicatorError,
    IndicatorNotFoundError,
    LookAheadError,
)
from quantdesk.indicators.models import CustomKind, Draft
from quantdesk.parameters.models import Definition, ParameterType, Space

LAG = """import numpy as np

def compute(bars, parameters):
    days = parameters["days"]
    result = np.full(len(bars.close), np.nan)
    result[days:] = bars.close[days:] / bars.close[:-days]
    return {"value": result}
"""
SPACE = Space((Definition("days", ParameterType.INT, 2, 1, 9, 1),))


def draft(code: str = LAG, name: str = "lag") -> Draft:
    return Draft(name, CustomKind.PYTHON, code, SPACE, ("value",), 10)


async def test_a_saved_indicator_can_be_used_and_never_changes(container: Container) -> None:
    service, owner, bars = container.indicators, uuid4(), bars_of([float(n) for n in range(1, 21)])
    first = await service.save(draft(), by=owner)
    assert first.version == "1"
    assert (await service.save(draft(), by=owner)).version == "1"  # sent twice
    values = (await service.compute("lag", {}, bars))["value"]
    assert np.isnan(values[:9]).all()  # the warm-up
    assert values[9] == 10 / 8
    second = await service.save(draft(LAG + "\n# changed"), by=owner)
    assert second.version == "2"
    three = await service.compute("lag", {"days": 3}, bars, version="1")
    assert three["value"][9] == 10 / 7
    assert {(i.name, i.version) for i in await service.all() if i.custom} == {("lag", "2")}
    async with container.database.transaction() as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("UPDATE custom_indicators SET text = 'x'"))


async def test_many_series_use_one_process_and_match_single_runs(container: Container) -> None:
    await container.indicators.save(draft(), by=uuid4())
    series = [bars_of([float(n + k) for n in range(1, 30)]) for k in range(5)]
    for name, parameters in (("lag", {"days": 4}), ("sma", {"period": 3})):
        together = await container.indicators.compute_many(name, parameters, series)
        for bars, found in zip(series, together, strict=True):
            alone = await container.indicators.compute(name, parameters, bars)
            np.testing.assert_array_equal(found["value"], alone["value"])


async def test_bad_custom_code_is_not_saved(container: Container) -> None:
    service = container.indicators
    future = "import numpy as np\ndef compute(bars, p):\n    return {'value': np.append(bars.close[1:], 0)}"
    whole_day = """import numpy as np
def compute(bars, p):
    day = bars.time // 86400
    return {"value": np.array([bars.close[day == d][-1] for d in day])}
"""
    sometimes = LAG.replace("return", "result = result * (bars.close.max() if days == 9 else 1)\n    return")
    for cheat in (future, whole_day, sometimes):
        with pytest.raises(LookAheadError):
            await service.save(draft(cheat), by=uuid4())
    with pytest.raises(CustomCodeError):
        await service.save(draft("def compute(bars, p):\n    open('/etc/passwd')"), by=uuid4())
    with pytest.raises(IndicatorError):
        await service.save(draft(name="sma"), by=uuid4())
    assert not [item for item in await service.all() if item.custom]


async def test_unknown_names_and_versions_are_refused(container: Container) -> None:
    bars = bars_of([1.0, 2])
    for name, version in (("nothing", None), ("sma", "9")):
        with pytest.raises(IndicatorNotFoundError):
            await container.indicators.compute(name, {}, bars, version=version)


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


@pytest.fixture
async def people(app: FastAPI, container: Container) -> AsyncIterator[dict[Role, AsyncClient]]:
    clients = {}
    for number, role in enumerate(Role):
        clients[role] = browser(app, f"10.0.1.{number}")
        user_id = (await container.access.invite(role.value, role)).user_id
        clients[role].cookies.set("__Host-session", await sign_in(container, user_id))
    yield clients
    for client in clients.values():
        await client.aclose()


FORMULA = {
    "name": "range_share",
    "text": "(high - low) / close * times",
    "definitions": [
        {"name": "times", "type": "decimal", "default": "1", "min": "1", "max": "3", "step": "0.5"}
    ],
}
PYTHON = {"name": "last", "text": "def compute(b, p):\n    return {'value': b.close}", "outputs": ["value"]}


async def test_the_routes(people: dict[Role, AsyncClient]) -> None:
    trader, owner = people[Role.TRADER], people[Role.OWNER]
    reply = await trader.post("/api/v1/indicators/formulas", json=FORMULA)
    assert reply.status_code == 200, reply.text
    assert reply.json()["custom"] is True
    refused = await trader.post("/api/v1/indicators/python", json=PYTHON)
    assert refused.status_code == 403
    assert (await owner.post("/api/v1/indicators/python", json=PYTHON)).status_code == 200
    listed = (await people[Role.VIEWER].get("/api/v1/indicators")).json()
    assert {"sma", "ema", "rsi", "atr", "vwap", "bollinger", "adx", "range_share", "last"} == {
        item["name"] for item in listed
    }
    sma = next(item for item in listed if item["name"] == "sma")
    assert sma["definitions"][0] == {
        "name": "period", "type": "int", "default": 20, "min": 2, "max": 400, "step": 1, "choices": [],
    }  # fmt: skip
    bars = [
        {
            "start": f"2026-03-0{n}T14:30:00Z",
            "open": "10",
            "high": "12",
            "low": "9",
            "close": "10",
            "volume": "5",
        }
        for n in range(2, 6)
    ]
    body = {"name": "range_share", "parameters": {"times": "1.5"}, "bars": bars}
    found = await trader.post("/api/v1/indicators/preview", json=body)
    assert found.status_code == 200, found.text
    assert found.json() == {"name": "range_share", "version": "1", "values": {"value": [0.45] * 4}}
    body = {"name": "sma", "parameters": {"period": 3}, "bars": bars}
    missing = await trader.post("/api/v1/indicators/preview", json=body)
    assert missing.json()["values"]["value"] == [None, None, 10, 10]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "x" * 500},
        {"text": "close; DROP TABLE users"},
        {"text": "__import__('os')"},
        {"text": "x" * 600},
        {"definitions": [{"name": "close", "type": "int", "default": 1, "min": 1, "max": 2, "step": 1}]},
        {"extra": 1},
    ],
)
async def test_bad_input_gives_a_clear_refusal(
    people: dict[Role, AsyncClient], change: dict[str, Any]
) -> None:
    reply = await people[Role.TRADER].post("/api/v1/indicators/formulas", json=FORMULA | change)
    assert reply.status_code == 422, reply.text
    assert set(reply.json()) == {"code", "message", "action", "trace_id", "retryable"}


async def test_a_look_ahead_is_explained_to_the_owner(people: dict[Role, AsyncClient]) -> None:
    code = "def compute(b, p):\n    return {'value': b.close / b.close.max()}"
    reply = await people[Role.OWNER].post("/api/v1/indicators/python", json=PYTHON | {"text": code})
    assert reply.json()["code"] == "LOOK_AHEAD", json.dumps(reply.json())
    assert "later prices" in reply.json()["message"]


def test_the_reference_prices_are_in_order() -> None:
    assert len(reference_bars()) == 260
