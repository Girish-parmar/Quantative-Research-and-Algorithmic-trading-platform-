# Decisions and unverified items

Newest decisions are at the bottom of each table. `UNVERIFIED` means nobody has confirmed it yet.

## Decisions

| No. | Date (UTC) | Task | Decision | Reason |
|---|---|---|---|---|
| D-001 | 2026-12-26 | T000 | Phase 0 work began before the approval lock was recorded. T000 to T003 stay "todo" in `progress/status.json`. | The owner wrote "No need approval". The audit tool cannot start or finish a task without `governance/lock.json`, and only the owner may create it. |
| D-002 | 2026-12-26 | T001 | Python 3.13. Every direct dependency has an exact version, and `uv.lock` fixes the rest. | Required by the build prompt. All chosen libraries install on 3.13, so no change of Python was needed. |
| D-003 | 2026-12-26 | T001 | The sample test is `backend/tests/fixtures/test_toolchain.py`. | It is the only test location listed for T001. |
| D-004 | 2026-12-26 | T001 | Test warnings count as failures. | A library that warns today often breaks later. |
| D-005 | 2026-12-26 | T002 | TypeScript 6.0.3, not 7.1.2. | `typescript-eslint` 8.77.0 supports only versions below 6.1.0. |
| D-006 | 2026-12-26 | T002 | Playwright 1.63.0, not 1.66.1. | It matches the browser already installed in the build environment. |
| D-007 | 2026-12-26 | T002 | The first browser test is `frontend/tests/e2e/start.spec.ts`, a folder listed under T100. | T002 needs one browser test, and that is the only approved place for it. |
| D-008 | 2026-12-26 | T003 | Container images are fixed by version and digest. Ports open on 127.0.0.1 only. | The same images every time, and nothing reachable from the network. |
| D-009 | 2026-12-26 | T003 | The backend container is a placeholder. It runs no application, and its health check connects to PostgreSQL and Redis. | The API is built in T013, which must replace the placeholder. |
| D-010 | 2026-12-26 | T003 | Local Redis has no password. | It is reachable only from this computer. The cloud version (T101) must set one. |
| D-011 | 2026-12-26 | T010 | Phase 1 (T010 to T013) was also built without the approval lock, and also stays "todo". | The owner wrote "continue without the lock". |
| D-012 | 2026-12-26 | T010 | The application refuses to start if live trading is on, in the file or the environment. | Safest choice until the owner's decision at T105. |
| D-013 | 2026-12-26 | T010 | Amounts are rounded to the cent only when asked, and halves move away from zero. | T034 must check this against each broker's own fee rules. |
| D-014 | 2026-12-26 | T011 | Integration tests start their own PostgreSQL and Redis with Docker Compose, and fail if Docker is missing. | A skipped safety test could look like a passed one. |
| D-015 | 2026-12-26 | T011 | Local Redis saves every write at once (`appendfsync always`). | With `everysec`, a crash could lose an event that was already marked as published. |
| D-016 | 2026-12-26 | T011 | An event that keeps failing stays in line and is reported. It is never dropped. | No event may be lost. T025 must raise an alert for it. |
| D-017 | 2026-12-26 | T012 | Codes added to the error list: `INPUT_NOT_FOUND`, `INPUT_TOO_LARGE`, `INPUT_WRONG_STATE`, `ACCESS_TOO_MANY_REQUESTS`, `SYSTEM_CONFIG`, `SYSTEM_UNAVAILABLE`, `SYSTEM_UNEXPECTED`. | The design gives example codes only, and these cases had none. |
| D-018 | 2026-12-26 | T013 | Login, permission and audit steps, and the live WebSocket, are not built yet. The only route is the public health check. | They need the `access` module (T020). An open WebSocket without login would be unsafe. |
| D-019 | 2026-12-26 | T013 | The API container replaces the placeholder from D-009. A separate step updates the database first. | The API never runs on an old database. |
| D-020 | 2026-12-26 | T013 | Limits: 1 MiB for a request and 300 requests a minute for each caller *(my choice)*. | Starting guesses, kept in `config/default.toml`. |

## Library licences

Read from each installed package's own metadata on 2026-12-26.

| Library | Version | Licence |
|---|---|---|
| alembic | 1.20.1 | MIT |
| alpaca-py | 0.45.0 | Apache-2.0 |
| duckdb | 2.0.1 | MIT |
| fastapi | 0.168.5 | MIT |
| ib-async | 3.1.0 | BSD-2-Clause |
| psycopg | 3.3.11 | LGPL-3.0-only |
| pyarrow | 27.0.0 | Apache-2.0 |
| pydantic | 2.14.4 | MIT |
| redis | 8.2.1 | MIT |
| sqlalchemy | 2.1.10 | MIT |
| uvicorn | 0.58.0 | BSD-3-Clause |
| hypothesis (tests only) | 6.179.0 | MPL-2.0 |
| mypy (tests only) | 2.5.0 | MIT |
| anyio (tests only) | 4.16.0 | MIT |
| httpx (tests only) | 0.29.0 | BSD-3-Clause |
| pytest (tests only) | 9.2.0 | MIT |
| ruff (tests only) | 0.17.8 | MIT |

## Unverified

| No. | Item | Needed by |
|---|---|---|
| U-001 | UNVERIFIED: `alpaca-py` and `ib-async` were installed but have not been run against a broker's paper account. | T064, T065 |
| U-002 | UNVERIFIED: Alpaca accepts an account from the owner's country. | T064 |
| U-003 | UNVERIFIED: the owner's bank and broker allow options and futures. Both stay blocked in `risk_limits.toml`. | T060 |
| U-004 | UNVERIFIED: the meanings of "FRV" and "RPG", and the modified PCR formula. | T041, T043, T044 |
| U-005 | UNVERIFIED: our client order ID (35 characters) fits each broker's length limit. | T064, T065 |
| U-006 | Open: old events in the Redis stream and the outbox are never cleaned up, so both grow slowly. | T025 |
| U-007 | Open: the rate limit sees only the direct caller. Behind the cloud web server it needs the real address. | T101 |
