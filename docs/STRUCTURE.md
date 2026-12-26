# Structure: files, folders and what each one builds

The project has 33 backend modules, 8 backend processes or shared app files, and 17 groups of screens. `governance/structure.json` holds the same list for the audit tool. If the two ever differ, the JSON file wins.

## The big picture

```
Browser (React)
   | HTTPS and live updates
API process: login, permissions, errors, rate limits
   |
PostgreSQL (accounts, orders, ledger)   Redis (messages, latest prices)   Parquet (history)
   |                  |                       |
Trader process   Market data process    Research process    Scheduler
   |                  |
Risk gate             Alpaca and Interactive Brokers prices
   |
Order router -> Alpaca | Interactive Brokers | Simulated broker

Watchdog process: separate, talks directly to each broker in an emergency
```

One order always travels this path: price, strategy, sizing, risk, order router, broker, fill, ledger. No step can be skipped.

## Folder overview

```
project/
├── governance/        locked: structure, tasks, rules, fingerprints
├── tools/             locked: the audit tool
├── progress/          task status and test evidence
├── change_requests/   proposals waiting for your decision
├── docs/              prompt, design, specifications, logs, runbooks
├── config/            defaults; your risk limits and pass marks are locked
├── backend/
│   ├── src/quantdesk/ one folder per module, plus apps/
│   ├── migrations/    database changes
│   └── tests/         unit, contract, integration, scenario, golden
├── frontend/
│   ├── src/features/  one folder per group of screens
│   ├── src/shared/    common parts
│   └── tests/e2e/     browser tests
└── infra/             containers, HTTPS and backup
```

## Standard files inside a module

Every module uses the same file names, so you always know where to look. Modules that do not need one leave it out.

| File | What it holds |
|---|---|
| `models.py` | Domain classes; no database or web code |
| `ports.py` | Interfaces this module needs or offers |
| `service.py` | Use cases; the public entry point |
| `repository.py` | Database reads and writes |
| `api.py` | Web routes and request schemas |
| `errors.py` | This module's error classes |

Each folder may also have an `__init__.py`. It lists what other modules may use.

## Your list and where it lives

| Module | Your item | What it does | May use |
|---|---|---|---|
| `core` | Error handling, middleware | Shared types and plumbing: money, time, IDs, events, errors, configuration, logging, state machine | nothing |
| `settings` | Settings | User and system settings with history | core |
| `access` | Security and access | Login, sessions, multi-factor login, roles, API keys, encrypted broker secrets, audit trail | core, settings |
| `users` | User management | User profiles; owner, trader and viewer roles; personal mode limits | core, access |
| `instruments` | Instrument management | Symbols, contracts, option chains, tick sizes, multipliers, broker symbol mapping | core |
| `parameters` | Parameters management | Typed parameter definitions, ranges, versions and saved sets | core |
| `market_events` | Event or ban list | Trading calendar, earnings, dividends, splits, policy dates, halts and trading restrictions | core, instruments |
| `history` | Historical data management | Download, check, version and serve past data | core, instruments |
| `livedata` | Live market data management | Live prices, bar building, stale-price detection, gap filling | core, instruments |
| `costs` | Slippages management | Commission, exchange and regulatory fees, borrow and margin interest, by broker and date | core, instruments |
| `slippage` | Liquidity and slippage | Expected fill price from spread, depth, size and volatility; compares with real fills | core, instruments |
| `indicators` | Indicator creation | Built-in and user indicators with one interface | core, parameters |
| `volatility` | Volatility management; IV, HV, FRV | Implied, historical and forecast volatility, percentile and rank | core, history, instruments, indicators |
| `features` | Features engineering | Point-in-time model inputs, with a register of when each was known | core, history, instruments, indicators, market_events, volatility |
| `options_analytics` | Analytics and indicator calculator | Open interest, build-up, put-call ratios, unwinding, seasonality and rotation | core, history, instruments, indicators, market_events, volatility |
| `scanner` | Scanner management | Runs saved conditions across many instruments and ranks the results | core, instruments, indicators, parameters, features, options_analytics, volatility, market_events |
| `sizing` | Position size management | Turns a signal into a quantity: fixed, volatility target, capped Kelly, risk per trade | core, instruments, parameters, volatility |
| `risk` | Risk management (separate) | Separate gate that every order must pass; it can only refuse or shrink | core, instruments, market_events, settings |
| `strategies` | Strategy management; operations using parameters | Strategy sets: entry, exit, adjustment, universal exit, versions and approval state | core, instruments, parameters, indicators, volatility, options_analytics, scanner, sizing |
| `brokers` | Broker management | One broker interface with interchangeable adapters | core, instruments, access |
| `portfolio` | Portfolio management | Accounts, cash, positions, profit and loss, Greeks, corporate actions | core, instruments, costs |
| `orders` | Orders management | Order life cycle, broker routing, reconciliation | core, instruments, risk, brokers, portfolio |
| `execution` | Entry, exit, adjustment in action | The trading loop shared by backtest, paper and live | core, instruments, market_events, slippage, sizing, risk, strategies, orders, portfolio |
| `performance` | Trade analytics; portfolio analytics | Portfolio and trade analytics | core, instruments, portfolio, costs |
| `backtest` | Backtesting strategy | Event-by-event tests using the same engine as live | core, instruments, history, market_events, costs, slippage, strategies, brokers, orders, portfolio, execution, performance |
| `validation` | Advanced method to verify accuracy | Decides if a result can be trusted; locks the final test | core, history, backtest, performance |
| `optimize` | Optimization; strategy parameter analysis | Parameter search and sensitivity maps | core, parameters, backtest, validation, performance |
| `portfolio_opt` | Portfolio optimization | Combines strategies and assets under limits | core, history, volatility, costs, performance, validation |
| `ml` | Machine, deep and reinforcement learning; neural network | Machine learning, neural networks and reinforcement learning, as signal sources only | core, history, features, parameters, costs, validation, performance |
| `notifications` | Notification management | Email, Telegram, browser and mobile alerts with priorities and quiet hours | core, settings |
| `emergency` | Emergency management | Kill switch, cancel all, flatten, broker lockout | core, settings, brokers, notifications |
| `operations` | Hardware and software management | Health of processes, disk, memory, clock, broker link and software versions; error log | core, settings, notifications |
| `automation` | Future scope of n8n | Later: signed webhooks for n8n; can never create an order | core, access, notifications |
| Governance and CI | Version or code quality | Audit tool, version locks, code checks and tests on every change | not a module |

"May use" is enforced. A module that uses anything else fails the audit. Modules never form a circle.

## Files special to each module

**core**

- `money.py`: Decimal prices and amounts with currency (T010)
- `clock.py`: The only source of time; live, backtest and test clocks (T010)
- `ids.py`: Unique IDs and client order IDs (T010)
- `domain.py`: Bar, Quote, Signal, OrderIntent, Order, Fill, Position (T010)
- `events.py`: Typed events (T010)
- `bus.py`: Event bus port; in-memory version (T010)
- `redis_bus.py`: Redis Streams version for several processes (T011)
- `errors.py`: Error classes and codes (T012)
- `config.py`: Typed settings; unknown keys are errors (T010)
- `logging.py`: JSON logs with trace ID; secrets removed (T012)
- `retry.py`: Timeout, backoff and circuit breaker (T012)
- `state_machine.py`: Allowed transitions only (T010)
- `database.py`: Sessions, transactions and outbox (T011)

**access**

- `crypto.py`: Encrypts secrets; key held outside the database (T020)
- `audit_trail.py`: Append-only record of sensitive actions (T020)

**instruments**

- `chains.py`: Expiries and strikes (T023)
- `symbol_map.py`: Our ID to and from each broker's ID (T023)

**parameters**

- `expressions.py`: Safe formulas; never uses eval (T024)

**market_events**

- `providers/us.py`: US calendar, halts, short-sale restrictions (T032)
- `providers/india.py`: NSE calendar and F&O ban list (T111, later)

**history**

- `quality.py`: Data checks that stop bad data (T030)
- `store.py`: Parquet files, hashes and DuckDB queries (T030)
- `providers/alpaca.py`: Alpaca bars and options (T031)
- `providers/ibkr.py`: Interactive Brokers bars (T031)
- `providers/csv_file.py`: Your own files (T030)
- `providers/synthetic.py`: Made-up data with known answers (T030)

**livedata**

- `aggregator.py`: Ticks to bars (T033)
- `staleness.py`: Marks old prices as unusable (T033)
- `providers/alpaca.py`: Alpaca stream (T064)
- `providers/ibkr.py`: Interactive Brokers stream (T065)
- `providers/replay.py`: Plays history as if live (T033)

**costs**

- `schedules/alpaca.json`: Fees with source and check date (T034)
- `schedules/ibkr.json`: Fees with source and check date (T034)

**slippage**

- `models.py`: Fixed, spread and square-root impact models (T035)
- `liquidity.py`: Liquidity score and refusal limits (T035)
- `calibration.py`: Fits the models to real fills (T035)

**indicators**

- `registry.py`: Finds and versions indicators (T040)
- `builtin.py`: Moving averages, RSI, ATR, VWAP, Bollinger, ADX (T040)
- `custom.py`: Checks and loads user indicators (T040)
- `sandbox.py`: Runs user code in a limited process (T040)

**volatility**

- `pricing.py`: Black-Scholes, American option price, Greeks, implied volatility (T041)
- `historical.py`: Close, Parkinson and Yang-Zhang estimates (T041)
- `forecast.py`: HAR and GARCH forecasts (T041)
- `percentile.py`: Percentile and range (T041)

**features**

- `pipeline.py`: Fit on past data, apply later (T042)
- `leakage.py`: Finds features that use the future (T042)

**options_analytics**

- `buildup.py`: Build-up and true build-up (T043)
- `pcr.py`: PCR and modified PCR (T043)
- `unwinding.py`: Highest open interest unwinding trigger (T043)
- `seasonality.py`: Month, weekday and expiry patterns (T044)
- `rotation.py`: Relative rotation, buy at low (T044)
- `signals.py`: Turns each measure into one common signal (T043)

**scanner**

- `conditions.py`: Condition tree shared with strategies (T045)

**risk**

- `rules/order_rules.py`: Price band, size, duplicate and stale price rules (T051)
- `rules/portfolio_rules.py`: Exposure, concentration, Greeks and margin rules (T051)
- `rules/loss_rules.py`: Daily loss, drawdown and trade count rules (T051)

**strategies**

- `schema.py`: The saved strategy format (T052)
- `evaluator.py`: Runs conditions on data known at that time (T052)
- `compiler.py`: Checks a visual strategy and turns it into rules (T052)
- `adjustments.py`: Repair once and repair continuous (T052)
- `lifecycle.py`: Draft to live approval states (T052)
- `python_api.py`: Interface for strategies written in Python (T052)

**brokers**

- `capabilities.py`: What each broker and account can do (T060)
- `adapters/simulated.py`: Used by backtests and paper trading (T060)
- `adapters/alpaca.py`: Alpaca trading and order updates (T064)
- `adapters/ibkr.py`: Interactive Brokers through IB Gateway (T065)
- `rate_limit.py`: Shared limiter for each broker account (T060)

**portfolio**

- `ledger.py`: Append-only record of every cash and position change (T053)

**orders**

- `lifecycle.py`: Order state machine (T061)
- `router.py`: The only code that calls a broker's submit (T061)
- `reconcile.py`: Compares our records with the broker (T061)

**execution**

- `engine.py`: Event to signal to size to risk to order (T062)
- `algos.py`: Limit chase, TWAP, VWAP, tranches (T066)

**performance**

- `metrics.py`: Return, Sharpe, Sortino, drawdown, VaR (T055)
- `trades.py`: Win rate, expectancy, best and worst excursion (T055)
- `attribution.py`: Profit split by strategy, cost and Greek (T055)

**backtest**

- `vectorised.py`: Fast first look; never used for approval (T070)

**validation**

- `splits.py`: Walk-forward, purged and combinatorial splits (T071)
- `trials.py`: Append-only count of every setting tried (T071)
- `statistics.py`: Deflated Sharpe, bootstrap, overfitting probability (T071)
- `gates.py`: Pass marks and verdict (T071)
- `holdout.py`: One-time final test lock (T071)

**optimize**

- `search.py`: Grid, random and Bayesian search (T072)
- `sensitivity.py`: Neighbour stability and heatmaps (T072)

**portfolio_opt**

- `methods.py`: Equal weight, inverse volatility, minimum variance, risk parity, HRP (T073)

**ml**

- `labels.py`: Labels that carry their answer date (T080)
- `classic.py`: Logistic regression, forest, boosting (T080)
- `neural.py`: Feed-forward, LSTM, small transformer (T081)
- `rl_env.py`: Trading environment with costs (T082)
- `rl_agents.py`: DQN and PPO (T082)
- `model_store.py`: Versioned models with data hash (T083)
- `serving.py`: Gives a signal; falls back to no signal (T083)
- `drift.py`: Warns when inputs or results change (T083)

**notifications**

- `channels.py`: One adapter per channel (T056)

**emergency**

- `watchdog.py`: Separate process that acts when the main one is silent (T063)
- `runbook.py`: Steps and confirmations for each level (T063)

**operations**

- `health.py`: Checks and heartbeats (T025)
- `error_log.py`: Groups errors by fingerprint (T025)
- `backups.py`: Backup and restore test (T025)

## Backend processes

| Path | What it builds | Task |
|---|---|---|
| `backend/src/quantdesk/apps/api.py` | Web API, login, middleware, live updates to the browser | T013 |
| `backend/src/quantdesk/apps/trader.py` | Runs strategies and orders; one process per broker account | T062 |
| `backend/src/quantdesk/apps/marketdata.py` | Runs price streams and bar building | T033 |
| `backend/src/quantdesk/apps/research.py` | Runs backtests, optimization and model training from a queue | T070 |
| `backend/src/quantdesk/apps/scheduler.py` | Runs daily jobs: logins, downloads, reconciliation, reports | T025 |
| `backend/src/quantdesk/apps/watchdog.py` | Independent emergency process | T063 |
| `backend/src/quantdesk/apps/wiring.py` | The only place where adapters are chosen and connected | T013 |
| `backend/src/quantdesk/apps/middleware.py` | Trace ID, errors, login, rate limit, request size, audit | T013 |

## Screens

| Path | What it builds | Task |
|---|---|---|
| `frontend/src/features/auth/**` | Login and multi-factor login | T090 |
| `frontend/src/features/dashboard/**` | Account, positions, profit and loss, health | T094 |
| `frontend/src/features/strategies/**` | Visual builder: sets, conditions, legs, adjustments, versions | T091 |
| `frontend/src/features/parameters/**` | Edit and compare parameter sets | T091 |
| `frontend/src/features/indicators/**` | Create and preview indicators | T091 |
| `frontend/src/features/scanner/**` | Build scans and view results | T092 |
| `frontend/src/features/analytics/**` | Open interest, PCR, volatility, seasonality, rotation | T092 |
| `frontend/src/features/research/**` | Backtests, optimization, heatmaps, verdicts, models | T093 |
| `frontend/src/features/portfolio/**` | Holdings, optimization, portfolio and trade analytics | T094 |
| `frontend/src/features/orders/**` | Approve, track and cancel orders | T095 |
| `frontend/src/features/risk/**` | Limits, usage and refusals | T095 |
| `frontend/src/features/emergency/**` | Kill switch and its history | T095 |
| `frontend/src/features/data/**` | Instruments, downloads, data quality, event list | T096 |
| `frontend/src/features/brokers/**` | Connect accounts and see their status | T096 |
| `frontend/src/features/notifications/**` | Alert rules and inbox | T096 |
| `frontend/src/features/operations/**` | System health, error log, versions | T096 |
| `frontend/src/features/settings/**` | Settings, users and security | T096 |

## Everything else

| Path | What it builds | Task |
|---|---|---|
| `backend/pyproject.toml` | Dependencies and tool settings | T001 |
| `backend/uv.lock` | Exact dependency versions | T001 |
| `backend/alembic.ini` | Database migration settings | T011 |
| `backend/migrations/**` | Database changes, in order | T011 |
| `backend/tests/conftest.py` | Shared test helpers | T001 |
| `backend/tests/fixtures/**` | Small checked data files | T001 |
| `backend/tests/contract/**` | One test set that every broker adapter must pass | T060 |
| `backend/tests/integration/**` | Database, queue and API tests | T011 |
| `backend/tests/scenario/**` | Failure and emergency tests | T063 |
| `backend/tests/golden/**` | Hand-calculated answers | T034 |
| `frontend/package.json` | Dependencies and scripts | T002 |
| `frontend/package-lock.json` | Exact versions | T002 |
| `frontend/index.html` | Page shell | T002 |
| `frontend/vite.config.ts` | Build settings | T002 |
| `frontend/tsconfig.json` | Strict TypeScript | T002 |
| `frontend/eslint.config.js` | Code checks | T002 |
| `frontend/playwright.config.ts` | Browser test settings | T002 |
| `frontend/public/**` | Icons and static files | T002 |
| `frontend/src/main.tsx` | Start file | T002 |
| `frontend/src/app/**` | Routes, layout, login guard, error screens, emergency button | T090 |
| `frontend/src/shared/**` | Buttons, tables, charts, number formats, API client | T090 |
| `frontend/src/api/generated/**` | Client made from the API; never edited by hand | T090 |
| `frontend/tests/e2e/**` | Browser tests of full journeys | T100 |
| `governance/structure.json` | This structure, readable by the audit tool | T000 |
| `governance/tasks.json` | Task definitions | T000 |
| `governance/lock.json` | Fingerprints of all locked files; created when you approve | T000 |
| `governance/RULES.md` | Do and don't rules | T000 |
| `governance/AUDIT.md` | How auditing and change requests work | T000 |
| `tools/audit.py` | Checks structure, tasks, rules and lock | T000 |
| `tools/test_audit.py` | Tests for the audit tool | T000 |
| `progress/status.json` | Task progress; the builder updates it | T000 |
| `progress/evidence/**` | Saved test output for each finished task | T000 |
| `change_requests/**` | Proposed changes awaiting your decision | T000 |
| `docs/BUILD_PROMPT.md` | How to build the app | T000 |
| `docs/STRUCTURE.md` | Readable structure | T000 |
| `docs/TASKS.md` | Readable task list | T000 |
| `docs/LOW_LEVEL_DESIGN.md` | Interfaces, states and tables | T000 |
| `docs/ANALYTICS_SPEC.md` | Formula and signal for each measure | T000 |
| `docs/ERRORS_AND_IMPROVEMENT.md` | Error tracing and improvement process | T000 |
| `docs/TEST_PLAN.md` | How the web app is tested | T000 |
| `docs/DECISIONS.md` | Design choices and unverified items | T001 |
| `docs/ERROR_LOG.md` | Mistakes found, causes and the test added | T001 |
| `docs/runbooks/**` | What to do when something breaks | T103 |
| `CLAUDE.md` | Standing instructions for the builder | T000 |
| `README.md` | How to start | T000 |
| `.claude/settings.json` | Blocks edits to locked files | T000 |
| `.github/workflows/ci.yml` | Runs all checks on every change | T000 |
| `.gitignore` | Files never saved to version control | T001 |
| `.env.example` | Setting names without values | T001 |
| `infra/docker-compose.yml` | PostgreSQL, Redis and the apps on your computer | T003 |
| `infra/docker-compose.prod.yml` | Cloud server version | T101 |
| `infra/Dockerfile.backend` | Backend image | T003 |
| `infra/Dockerfile.frontend` | Frontend image | T003 |
| `infra/Caddyfile` | HTTPS and routing | T101 |
| `infra/backup.sh` | Encrypted backup | T101 |
| `config/default.toml` | Safe defaults; live trading off | T010 |
| `config/risk_limits.toml` | Your risk limits; locked | T000 |
| `config/gates.toml` | Your pass marks; locked | T000 |
