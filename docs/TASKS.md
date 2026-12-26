# Task list

There are 62 tasks. Work goes in order of the "Needs" column. The files for each task are marked in `governance/structure.json`. Run `python tools/audit.py next` to see what can start.

A task is finished only when every line under "Finished when" has an automated test, or your own confirmation where it says so, and its output is saved in `progress/evidence/`.

## Useful stopping points

| After phase | You have |
|---|---|
| 4 | Data, indicators, scanner and options analytics engine |
| 6 | Working paper trading without screens |
| 7 | Trustworthy backtests and optimization |
| 9 | The complete web application |
| 10 | A deployed system with 60 days of paper trading behind it |


## Phase 0. Foundation

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T000 | Install the governance pack and record your approval lock | nothing | audit check passes on the empty project. You have run the lock command and kept the seal. |
| T001 | Backend project, dependency lock, test runner, decision log | T000 | A sample test passes in a clean environment. Lint and type checks pass. |
| T002 | Frontend project with strict TypeScript | T000 | The page builds and one browser test opens it. |
| T003 | Local PostgreSQL, Redis and app containers | T001, T002 | One command starts everything. Health checks turn green. |

## Phase 1. Core

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T010 | Core types: money, clock, IDs, events, in-memory bus, configuration, state machine | T001 | Money never uses float. A forbidden state change raises an error. An unknown setting stops startup. |
| T011 | Database, migrations, outbox and Redis bus | T003, T010 | A crash between save and publish loses no event. A repeated event has no second effect. Every migration goes up and down. |
| T012 | Error classes, safe logging, retry and circuit breaker | T010 | A planted secret never appears in logs. A timed-out order call is never retried blindly. |
| T013 | API app, middleware and wiring | T011, T012 | Every error uses the one error format with a trace ID. Oversized and too frequent requests are refused. |

## Phase 2. Accounts and reference data

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T020 | Login, multi-factor login, roles, encrypted broker secrets, audit trail | T013, T022 | Permission test covers every route. The database holds no readable secret. The audit trail cannot be updated or deleted by the app. |
| T021 | User management with a personal-mode limit | T020 | A viewer cannot trade or change limits. |
| T022 | Settings with history | T013 | Each change shows who, when, old and new value. |
| T023 | Instruments, option chains and broker symbol mapping | T011 | A symbol maps to each broker and back without loss. Adjusted and expired option contracts are handled. |
| T024 | Parameters with types, ranges, versions and safe formulas | T010 | Out-of-range values are refused. A formula cannot reach files, network or Python internals. |
| T025 | Health checks, error log, scheduler and backup service | T013, T022, T056 | A stopped process raises an alert within 60 seconds. Repeated errors are grouped, not repeated. |

## Phase 3. Market data and costs

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T030 | History store, data checks, CSV and synthetic data | T023 | Each planted data error is caught. A changed raw file is refused. Results are the same on every run. |
| T031 | Alpaca and Interactive Brokers history downloads | T030, T020 | Recorded-response tests pass without a network. Limits are respected and a stopped download resumes. Missing history is reported, never filled silently. |
| T032 | Trading calendar, events, halts and restrictions | T023 | Daylight saving and half days are correct. An event is never visible before it was announced. |
| T033 | Live prices, bars, replay and stale-price detection | T011, T023, T032 | Replay gives the same bars as history. A stale price is marked and blocks new entries. Reconnect fills the gap. |
| T034 | Cost schedules for both brokers | T023 | Hand-calculated orders match to the cent. Each fee has a source and check date. |
| T035 | Slippage and liquidity models | T030, T034 | A larger order never gets a better modelled price. Illiquid contracts are refused. |

## Phase 4. Indicators and analytics

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T040 | Indicator registry, built-in indicators and safe custom indicators | T024, T030 | Built-ins match reference values. An indicator that uses the future is caught. Custom code cannot reach network or files. |
| T041 | Volatility: implied, historical, forecast, percentile | T040 | Put-call parity and numerical Greeks agree. Bad quotes give no value, not a wrong value. |
| T042 | Feature pipeline and leak finder | T041, T032 | Results on cut data equal the full run. Fitting on future data is impossible through the public interface. |
| T043 | Open interest build-up, PCR, unwinding trigger | T041, T032 | All cases in the analytics specification pass. Each reading shows its data date. Signals start as research only. |
| T044 | Seasonality and rotation | T040, T032 | Every pattern shows its sample size. Multiple testing is corrected. |
| T045 | Scanner | T042, T043, T044 | The same conditions give the same answer in scanner and strategy. 500 instruments finish within the time budget. |

## Phase 5. Strategy, risk and portfolio

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T050 | Position sizing | T041 | Size never exceeds cash, limit or liquidity. Bad inputs give zero size. |
| T051 | Risk engine and rules | T032, T022 | Each rule has allow, shrink and refuse tests. A failing rule refuses the order. Orders that only reduce risk are still allowed. |
| T052 | Strategies: sets, entry, exit, adjustment, universal exit, versions, approval states | T045, T050 | Repair once fires once, even after a restart. An approved version cannot be edited. Stop looping halts repeated entries. |
| T053 | Portfolio ledger, positions and profit | T034 | The ledger always balances. Partial fills, splits and assignment match hand calculations. |
| T055 | Trade and portfolio analytics | T053 | Metrics match hand calculations. Too few trades is shown as weak evidence. |
| T056 | Notifications | T022 | Critical alerts ignore quiet hours. One failed channel falls back to another. |

## Phase 6. Orders and brokers

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T060 | Broker interface, simulated broker and contract tests | T023, T020, T035 | The simulated broker passes every contract test. Rejects, partial fills and late messages are simulated. |
| T061 | Orders: life cycle, router, reconciliation | T051, T053, T060 | No path reaches a broker without a risk decision. A timeout checks the broker before any new attempt. Unknown broker positions stop new entries. |
| T062 | Shared trading engine | T052, T061, T033 | The same data gives the same orders in backtest and replay. A restart creates no duplicate order. |
| T063 | Emergency levels and watchdog | T061, T056 | The kill switch works when the main app and database are down. Flatten never opens a new position. |
| T064 | Alpaca adapter, paper account only | T061, T033 | Contract tests pass on recorded messages. Optional paper-account test passes with your keys. The live address is refused by default. |
| T065 | Interactive Brokers adapter, paper account only | T061, T033 | Contract tests pass on recorded messages. Daily restart and weekly login loss are handled. The live port is refused by default. |
| T066 | Execution methods: limit chase, TWAP, VWAP, tranches | T062 | Total quantity never exceeds the parent order. Each method stops at its time or price limit. |

## Phase 7. Research and validation

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T070 | Event backtester and research worker | T062, T055 | Signals at one bar fill no earlier than the next. It agrees with the fast version when costs are zero. |
| T071 | Validation, trial count, gates and final-test lock | T070 | Strategies on random data pass no more often than the set false-pass rate. A planted real edge passes. A second final test is refused. |
| T072 | Optimization and parameter analysis | T071 | Every trial is recorded, including failures. Search never sees the final test. |
| T073 | Portfolio optimization | T071 | Weights obey all limits. Equal weight is always shown as the comparison. |

## Phase 8. Learning models

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T080 | Labels and classic machine learning | T042, T071 | Training answers end before the test starts. A dummy model is always the comparison. |
| T081 | Neural networks | T080 | Five seeds are reported. It must beat classic models to continue. |
| T082 | Reinforcement learning | T080 | Environment profit equals ledger profit on fixed actions. It is compared with holding, doing nothing and random actions. |
| T083 | Model versions, serving and drift alerts | T080, T025 | A late or failed model gives no signal. A model cannot send an order. |

## Phase 9. Web screens

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T090 | App shell, login, error screens and generated API client | T021, T002 | Lost connection is visible on every page. No secret is stored in browser storage. |
| T091 | Strategy builder, parameters and indicators | T090, T052 | A strategy with entry, exit and adjustment is built using only the screen. Saved and reopened strategies are identical. |
| T092 | Scanner and analytics screens | T090, T045 | Every chart shows data time and delay. Missing data is not drawn as zero. |
| T093 | Research screens | T090, T072, T083 | Costs, trades and number of trials show beside every result. |
| T094 | Dashboard and portfolio screens | T090, T055, T073 | Totals match the ledger. |
| T095 | Orders, risk and emergency screens | T090, T063 | Paper and live look clearly different. A double click sends one order. The emergency button is on every page. |
| T096 | Data, brokers, notifications, operations and settings screens | T090, T025, T032 | Saved keys are never shown again. |

## Phase 10. Release checks

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T100 | Full web application tests | T091, T092, T093, T094, T095, T096, T066 | Every journey in the test plan passes. Accessibility and speed budgets pass. |
| T101 | Cloud deployment, HTTPS, backup and restore | T100 | A restore on a clean server passes reconciliation. |
| T102 | Security review | T101 | No open high or critical finding. Dependency and secret scans pass. |
| T103 | Failure drills and runbooks | T101, T065, T064 | Each drill in the test plan has been run and recorded. |
| T104 | 60 trading days of paper trading | T103, T102 | Zero unexplained differences with the broker. Real slippage is within 1.5 times the assumed level. |
| T105 | Your live trading decision | T104 | You approve in writing, with your own account limits. The builder does not perform this task. |

## Phase 11. Later

| Task | What to build | Needs | Finished when |
|---|---|---|---|
| T110 | n8n webhooks | T105 | Signatures are checked. No route can create an order. |
| T111 | India market pack | T105 | NSE calendar, lots, charges and ban list pass their tests. |
