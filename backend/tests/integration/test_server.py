"""The cloud version, for real: a server with trades is saved, removed, and comes back on a clean one.

SERVER_COMPOSE names one more Compose file, for a computer that needs its own settings.
"""

import base64
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import Client, HTTPTransport, Request, Response

from quantdesk.access.crypto import one_time_code
from quantdesk.core.clock import SystemClock

ROOT = Path(__file__).resolve().parents[3]
SITE = "desk.test"
PASSWORD = "a long test password"  # noqa: S105
FILES = ("infra/docker-compose.yml", "infra/docker-compose.prod.yml")

TRADE = """
import asyncio, json, os
from datetime import timedelta
from decimal import Decimal as D
from uuid import uuid4
from quantdesk.access.crypto import one_time_code
from quantdesk.access.models import Role
from quantdesk.apps.wiring import build_container
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SimulatedClock, SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Leg, Mode, OrderIntent, Purpose, Quote, Side, Timeframe
from quantdesk.core.ids import new_trace_id
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.instruments.models import Instrument, Kind, Source
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository
from quantdesk.portfolio.models import Details

async def main():
    now = SystemClock().now()
    first = build_container(settings_from_environment(os.environ))
    clock = SimulatedClock(first.calendar.sessions(now - timedelta(days=9), now)[-1].opens + timedelta(hours=1))
    invited = await first.access.invite("olive", Role.OWNER)
    _, phone = await first.access.start_invitation(invited.token)
    await first.access.finish_invitation(invited.token, PASSWORD, one_time_code(phone, SystemClock().now()))
    await first.close()
    c = build_container(settings_from_environment(os.environ), clock)
    now, by = clock.now(), invited.user_id
    account = (await c.portfolio.open_account("Paper", Mode.PAPER, by=by)).id
    await c.portfolio.deposit(account, D(100_000), Details(now, "start", "t"))
    await c.brokers.connect(account, BrokerName.SIMULATED, {"cash": "100000"}, by=by)
    days = [d for d in c.calendar.sessions(now - timedelta(days=50), now) if d.closes < now][-25:]
    item = Instrument(uuid4(), Kind.SHARE, "ACME", "NYSE", "USD", D(1), D("0.01"), days[0].opens - timedelta(days=9))
    await c.instruments.add(item, {Source.ALPACA: "ACME"})
    await c.livedata.watch(item.id)
    rows = tuple(RawBar(d.opens, d.closes, D(100), D(100), D(100), D(100), D(1_000_000)) for d in days)
    series = Series(item.id, Timeframe.D1, "sample", Adjustment.RAW)
    mine = Incoming(series, days[0].opens, days[-1].closes, rows, ((b"my own prices", "csv"),))
    await c.history.save(mine, by=by, accept_reason="made up")
    many, bid, ask = D(1000), D("99.99"), D("100.01")
    async with c.database.transaction() as session:
        await LiveRepository(session).save_price(LivePrice(item.id, bid, ask, many, many, None, now, now, None))
    broker = await c.brokers.of(account)
    await c.orders.reconcile(account)
    leg = Leg(item.id, Side.BUY, D(5), True)
    wish = OrderIntent(uuid4(), account, uuid4(), Mode.PAPER, (leg,), D("100.10"), Purpose.ENTRY, now, new_trace_id(clock))
    order = await c.orders.place(wish)
    await broker.on_quote(Quote(item.id, bid, ask, many, many, now, now))
    for update in (await broker.waiting(account, 0))[1]:
        await c.orders.handle(account, update)
    print(json.dumps({"state": (await c.orders.get(order.id)).state, "why": order.reason, "account": str(account), "phone": phone}))
    await c.close()

asyncio.run(main())
"""  # noqa: E501

LOOK = """
import asyncio, json, os
from uuid import UUID
from quantdesk.apps.wiring import build_container
from quantdesk.core.config import settings_from_environment

async def main():
    c = build_container(settings_from_environment(os.environ))
    value = await c.portfolio.value(UUID(ACCOUNT))
    folder = c.settings.history.directory
    files = [f.read_bytes().decode(errors="ignore") for f in folder.rglob("*") if f.is_file()]
    print(json.dumps({
        "held": [[held.symbol, str(held.quantity), str(held.average_price)] for held in value.held],
        "cash": str(value.cash),
        "my file": "my own prices" in files,
    }))
    await c.close()

asyncio.run(main())
"""

REPORT = """
import asyncio, json, os
from quantdesk.apps.wiring import build_container
from quantdesk.core.config import settings_from_environment

async def main():
    c = build_container(settings_from_environment(os.environ))
    report = await c.operations.report()
    silent = [item.name for item in report.processes if not item.running]
    print(json.dumps({"problems": [item.detail for item in report.items if not item.ok], "silent": silent}))
    await c.close()

asyncio.run(main())
"""


class Server:
    """One Compose project is one computer: its own passwords and its own disk."""

    def __init__(self, folder: Path, name: str, master_key: str) -> None:
        folder.mkdir()
        values = {
            "SITE_ADDRESS": SITE,
            "SITE_TLS": "tls internal",
            "TIME_SERVER": "",
            "WEB_NETWORK": "172.30.91.0/28",
            "MASTER_KEY": master_key,
        }
        for word in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "REDIS_PASSWORD"):
            values[word] = secrets.token_hex(16)
        self.secrets = [value for word, value in values.items() if "PASSWORD" in word or "KEY" in word]
        file, ports = folder / "server.env", folder / "ports.yml"
        file.write_text("".join(f"{word}={value}\n" for word, value in values.items()))
        ports.write_text(
            'services: {frontend: {ports: !override ["127.0.0.1:18080:80", "127.0.0.1:18443:443"]}}'
        )
        more = [os.environ["SERVER_COMPOSE"]] if "SERVER_COMPOSE" in os.environ else []
        self.files = [*FILES, str(ports), *more]
        self.environment = {
            word: value for word, value in os.environ.items() if word not in values
        } | {
            "COMPOSE_PROJECT_NAME": name,
            "COMPOSE_FILES": " ".join(self.files),
            "ENV_FILE": str(file),
            "BACKUP_KEY_FILE": str(folder.parent / "copies.key"),
            "BACKUP_DIR": str(folder / "copies"),
        }  # fmt: skip
        self.compose = ["docker", "compose", "--env-file", str(file)]
        for each in self.files:
            self.compose += ["--file", each]

    def run(self, *words: str, given: str = "") -> str:
        done = subprocess.run(  # noqa: S603 - fixed command, no outside input
            [*self.compose, *words],
            env=self.environment,
            input=given,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        assert done.returncode == 0, done.stderr[-3000:]
        return done.stdout

    def python(self, program: str) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.run("exec", "-T", "api", "python", "-", given=program))
        return found

    def backup(self, *words: str, **change: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [str(ROOT / "infra/backup.sh"), *words],
            env=self.environment | change,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )


class Browser(HTTPTransport):
    """Opens the site as a browser does, although its name is not known on the internet."""

    def handle_request(self, request: Request) -> Response:
        port = 18443 if request.url.scheme == "https" else 18080
        request.extensions["sni_hostname"] = SITE
        request.url = request.url.copy_with(host="127.0.0.1", port=port)
        return super().handle_request(request)


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "copies.key").write_text(secrets.token_hex(16))
    (tmp_path / "copies.key").chmod(0o600)
    (tmp_path / "second").mkdir()
    yield tmp_path
    for server in ("old", "new"):
        if (tmp_path / server).exists():
            Server(tmp_path / server / "end", f"quantdesk-test-{server}", "x").run("down", "--volumes")


def test_a_server_comes_back_on_a_clean_computer(place: Path) -> None:
    master_key = base64.b64encode(secrets.token_bytes(32)).decode()
    old = Server(place / "old", "quantdesk-test-old", master_key)
    old.run("up", "--build", "--detach", "--wait")
    made = old.python(TRADE.replace("PASSWORD", repr(PASSWORD)))
    assert made["state"] == "filled", made
    before = old.python(LOOK.replace("ACCOUNT", repr(made["account"])))
    assert before["held"] == [["ACME", "5", "100.0100000000"]]
    assert before["my file"]

    saved = old.backup("save", BACKUP_TO=str(place / "second"))
    assert saved.returncode == 0, saved.stderr
    (copy,) = (place / "second").iterdir()
    content = copy.read_bytes()
    assert not [word for word in [*old.secrets, "my own prices", "olive"] if word.encode() in content]
    assert old.backup("check", str(copy)).returncode == 0
    (place / "other.key").write_text("another password")
    (place / "other.key").chmod(0o600)
    assert old.backup("check", str(copy), BACKUP_KEY_FILE=str(place / "other.key")).returncode != 0
    damaged = place / "damaged"
    damaged.write_bytes(content[:-200] + bytes(100) + content[-100:])
    assert old.backup("check", str(damaged)).returncode != 0
    assert "running" in old.backup("restore", str(copy)).stderr
    old.run("down", "--volumes")  # the old computer is gone, with its disk

    new = Server(place / "new", "quantdesk-test-new", master_key)
    assert new.backup("restore", str(damaged)).returncode != 0
    back = new.backup("restore", str(copy))
    assert back.returncode == 0, back.stdout + back.stderr
    assert "The ledger, the broker and the stored secrets agree." in back.stdout
    new.run("up", "--build", "--detach", "--wait")
    assert new.python(LOOK.replace("ACCOUNT", repr(made["account"]))) == before
    look_from_outside(new, made["phone"])
    new.run("stop")
    assert "already has data" in new.backup("restore", str(copy)).stderr


def look_from_outside(server: Server, phone: str) -> None:
    certificate = server.run("exec", "-T", "frontend", "cat", "/data/caddy/pki/authorities/local/root.crt")
    trust = ssl.create_default_context(cadata=certificate)
    with Client(transport=Browser(verify=trust), base_url=f"https://{SITE}") as browser:
        plain = browser.get(f"http://{SITE}/orders")
        assert (plain.status_code, plain.headers["location"]) == (308, f"https://{SITE}/orders")
        page = browser.get("/orders")
        assert "<title>" in page.text
        assert "max-age=31536000" in page.headers["strict-transport-security"]
        assert "server" not in page.headers
        rule = re.search(r"default-src[^\"]*", (ROOT / "frontend/vite.config.ts").read_text())
        assert rule is not None
        assert page.headers["content-security-policy"] == rule.group()
        assert browser.get("/assets/missing.js").status_code == 404

        login = {"name": "olive", "password": PASSWORD, "code": one_time_code(phone, SystemClock().now())}
        headers = {"Origin": f"https://{SITE}", "X-Forwarded-For": "203.0.113.9"}
        reply = browser.post("/api/v1/auth/login", json=login, headers=headers)
        assert reply.is_success, reply.text
        assert "secure" in reply.headers["set-cookie"].lower()
        web = server.run("exec", "-T", "frontend", "hostname", "-i").strip()
        words = "select distinct address from audit_events where at > now() - interval '1 minute'"
        seen = server.run(
            "exec", "-T", "postgres", "psql", "-U", "quantdesk", "-d", "quantdesk", "-Atc", words
        ).split()
        assert len(seen) == 1, seen
        assert seen[0] not in {web, "203.0.113.9"}

        until = time.monotonic() + 240  # the first backup of the day has to be made
        while browser.get("/api/v1/health/everything").status_code != 200:
            assert time.monotonic() < until, server.python(REPORT)
            time.sleep(3)


def rules(*files: str) -> dict[str, Any]:
    program = shutil.which("docker")
    assert program is not None
    names = ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "MASTER_KEY", "REDIS_PASSWORD")
    values = {"PATH": os.environ["PATH"], "SITE_ADDRESS": SITE} | dict.fromkeys(names, "word")
    command = [program, "compose", "--env-file", "/dev/null", "--profile", "backup"]
    for file in files:
        command += ["--file", str(ROOT / file)]
    command += ["config", "--format", "json"]
    done = subprocess.run(command, env=values, capture_output=True, text=True, check=True)  # noqa: S603
    found: dict[str, Any] = json.loads(done.stdout)["services"]
    return found


def test_only_the_web_server_is_open_to_the_network() -> None:
    here, cloud = rules(FILES[0]), rules(*FILES)
    assert {port["host_ip"] for item in here.values() for port in item.get("ports", ())} == {"127.0.0.1"}
    assert {name for name, item in cloud.items() if item.get("ports")} == {"frontend"}
    assert {port["published"] for port in cloud["frontend"]["ports"]} == {"80", "443"}
    assert set(cloud["postgres"]["networks"]) == set(cloud["redis"]["networks"]) == {"stores"}
    assert set(cloud["frontend"]["networks"]) == {"web"}
    for name, item in cloud.items():
        assert (item["cap_drop"], item["read_only"]) == (["ALL"], True), name
        assert item["security_opt"] == ["no-new-privileges:true"], name
        assert item["logging"]["options"] == {"max-size": "20m", "max-file": "5"}, name
    for item in cloud.values():  # nothing about real money can come in through these files
        assert not [word for word in item.get("environment", {}) if "LIVE" in word or "TRADING" in word]
