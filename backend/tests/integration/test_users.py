from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from integration_helpers import browser, sign_in

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container

USERS = "/api/v1/users"


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


@pytest.fixture
async def owner(app: FastAPI, container: Container) -> AsyncIterator[AsyncClient]:
    async with browser(app) as client:
        user_id = (await container.access.invite("olive", Role.OWNER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user_id))
        yield client


async def invite(owner: AsyncClient, name: str, role: str = "viewer") -> str:
    reply = await owner.post(USERS, json={"name": name, "role": role})
    assert reply.status_code == 200, reply.text
    assert reply.json()["token"]
    return str(reply.json()["user_id"])


async def test_the_owner_invites_and_lists_people(owner: AsyncClient) -> None:
    await invite(owner, "vera")
    people = (await owner.get(USERS)).json()
    assert [(p["name"], p["role"], p["status"], p["relation"]) for p in people] == [
        ("olive", "owner", "active", "self"),
        ("vera", "viewer", "invited", "family"),
    ]
    assert "token" not in str(people)


async def test_personal_mode_limits_the_number_of_people(owner: AsyncClient) -> None:
    """The test settings allow four people."""
    ids = [await invite(owner, name) for name in ("a", "b", "c")]
    refused = await owner.post(USERS, json={"name": "d", "role": "viewer"})
    assert refused.status_code == 422
    assert "4 people" in refused.json()["message"]
    assert (await owner.post(f"{USERS}/{ids[0]}/disable")).status_code == 200
    await invite(owner, "d")
    no_room = await owner.post(f"{USERS}/{ids[0]}/reset-login")  # it would be the fifth person
    assert (no_room.status_code, "4 people" in no_room.json()["message"]) == (422, True)


async def test_nobody_becomes_owner_and_the_owner_stays(owner: AsyncClient) -> None:
    vera = await invite(owner, "vera")
    assert (await owner.post(USERS, json={"name": "x", "role": "owner"})).status_code == 422
    assert (await owner.put(f"{USERS}/{vera}/role", json={"role": "owner"})).status_code == 422
    olive = (await owner.get(USERS)).json()[0]["user_id"]
    assert (await owner.put(f"{USERS}/{olive}/role", json={"role": "viewer"})).status_code == 422
    assert (await owner.post(f"{USERS}/{olive}/disable")).status_code == 422
    assert (await owner.post(f"{USERS}/{uuid4()}/disable")).status_code == 404


async def test_a_new_role_or_a_disabled_login_works_at_once(
    owner: AsyncClient, app: FastAPI, container: Container
) -> None:
    accounts = {}
    for name, change in (
        ("tom", ("put", "role", {"role": "viewer"})),
        ("tim", ("post", "disable", None)),
        ("tia", ("post", "reset-login", None)),
    ):
        user_id = await invite(owner, name, "trader")
        async with browser(app, "10.0.0.5") as client:
            client.cookies.set(
                "__Host-session",
                await sign_in(
                    container, next(a.user_id for a in await container.access.accounts() if a.name == name)
                ),
            )
            assert (await client.get("/api/v1/auth/me")).status_code == 200
            method, path, body = change
            assert (await owner.request(method, f"{USERS}/{user_id}/{path}", json=body)).status_code == 200
            assert (await client.get("/api/v1/auth/me")).status_code == 401
        accounts[name] = user_id
    states = {p["name"]: (p["role"], p["status"]) for p in (await owner.get(USERS)).json()}
    assert states["tom"] == ("viewer", "active")
    assert states["tim"] == ("trader", "disabled")
    assert states["tia"] == ("trader", "invited")


async def test_each_person_edits_only_their_own_profile(
    owner: AsyncClient, app: FastAPI, container: Container
) -> None:
    await invite(owner, "vera")
    vera = next(a.user_id for a in await container.access.accounts() if a.name == "vera")
    async with browser(app) as client:
        client.cookies.set("__Host-session", await sign_in(container, vera))
        changed = await client.put(f"{USERS}/me", json={"display_name": "Vera V."})
        assert changed.json()["display_name"] == "Vera V."
        sneaky = await client.put(f"{USERS}/me", json={"display_name": "Vera", "role": "owner"})
        assert sneaky.status_code == 422
        assert (await client.get(f"{USERS}/me")).json()["role"] == "viewer"
        assert (await client.get(USERS)).status_code == 403
    names = {p["name"]: p["display_name"] for p in (await owner.get(USERS)).json()}
    assert names == {"olive": "olive", "vera": "Vera V."}
