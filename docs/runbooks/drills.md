# Failure drills

Each drill is a thing that goes wrong while the app is running. The test plan asks you to run all 17 at
least once before going live. This page says what each drill tests and what you should see.

The drills are tested in `backend/tests/scenario/test_drills.py` and the existing tests named below.
Run them with `uv run pytest tests/scenario/test_drills.py -v` from the backend folder.

## F01 — The broker accepts the order, but the reply is lost

**What happens:** the order is marked UNKNOWN. The next tick finds it by its ID and marks it ACCEPTED.
No second order is sent.

**Also tested in:** `tests/contract/test_simulated.py`, `tests/contract/test_alpaca.py`,
`tests/contract/test_ibkr_broker.py` (the `lose_reply` flag).

## F02 — The same fill arrives twice

**What happens:** the fill is counted once. The position stays the same.

**Also tested in:** `tests/unit/orders/test_orders.py::test_every_message_twice_and_backwards`.

## F03 — A fill arrives before the acceptance

**What happens:** the final position is right; the order ends at FILLED.

**Also tested in:** `tests/unit/orders/test_orders.py::test_a_trade_before_the_acceptance`.

## F04 — The trader stops between saving and sending

**What happens:** after restart there is one order or none, never two.

**Also tested in:** `tests/unit/orders/test_orders.py::test_a_stop_between_saving_and_sending`.

## F05 — Prices stop while a position is open

**What happens:** no new entries. The strategy sees `without_price` and waits.
An exit with an old price still works (the risk gate does not block exits on stale prices).

**Also tested in:** `tests/unit/execution/test_engine.py::test_an_entry_waits_for_a_fresh_price`,
`tests/unit/risk/test_rules.py` (the `fresh_prices` cases).

## F06 — One leg of a spread fills on a broker without combined orders

**What happens:** the broker refuses an order that has more legs than it allows. The error says
"at most N legs". The order never reaches the exchange.

**Also tested in:** `tests/unit/brokers/test_limits.py`.

## F07 — IB Gateway restarts or needs its weekly login

**What happens:** an alert, the connection comes back, the records are compared, and only after a
clean comparison do new entries go through.

**Also tested in:** `tests/integration/test_ibkr_account.py::test_the_daily_restart_in_the_middle_of_trading`.

**What you must do:** log in to IB Gateway every week. It restarts and all connections break for a few seconds.
The app reconnects by itself. If the app is on a server, check that the weekly restart happens on a Saturday
(US market time), not during trading hours.

## F08 — The database stops

**What happens:** no new order can be saved. The watchdog, which works on files and the broker alone,
still cancels open orders and can still raise the emergency.

**Also tested in:** `tests/scenario/test_emergencies.py::test_f08_without_the_database_the_watchdog_cancels`.

## F09 — Redis stops

**What happens:** processes that use Redis (pub-sub, events) pause. When Redis comes back, they continue.
The health check reports `SYSTEM_UNAVAILABLE`.

**Also tested in:** `tests/integration/test_server.py` (the stack-level test), `tests/integration/test_operations.py`.

## F10 — You trade by hand in the broker's own app

**What happens:** the next comparison finds the difference. New entries are paused. Exits still work.
The difference appears in the check log and in the app.

**Also tested in:** `tests/unit/orders/test_orders.py::test_a_trade_by_hand_stops_entries_but_not_exits`.

## F11 — An option is assigned overnight

**What happens:** the ledger function records an assignment: the option leaves at zero, shares arrive at the strike
price. The position and cash are right.

**What is not automatic yet:** the app does not detect an assignment by itself during the comparison.
It shows as a position difference and entries pause until a person records a correction or the
`settle_option` function is called through the app. UNVERIFIED: Alpaca says assignments arrive as
position changes; a future version should read them and record automatically.

**Also tested in:** `tests/unit/portfolio/test_ledger.py` (the assignment, exercise, and expiry tests).

## F12 — The clock changes for daylight saving, or the market closes early

**What happens:** the trading calendar gives the right open and close times in UTC.
The app uses these times, never a hard-coded hour.

**Also tested in:** `tests/unit/market_events/test_us_calendar.py::test_daylight_saving_and_half_days`.

## F13 — A fast price fall with wide spreads

**What happens:** the risk gate catches the new order against the changed equity and position limits.
An order for a size that the account can no longer pay for is refused.

**Also tested in:** `tests/unit/risk/test_rules.py`, `tests/integration/test_trader.py`.

## F14 — A split or an option contract adjustment

**What happens:** the split function moves the quantity from the old instrument to the new one.
The cost stays the same. An adjusted option contract refuses assignment (it delivers something unusual;
the person must record a correction).

**What is not automatic yet:** the app does not detect a split by itself during the comparison.
It shows as two position differences (the old instrument and the new one) and entries pause.
UNVERIFIED: Alpaca prices may not be split-adjusted; the history provider does not adjust past
prices by itself either.

**Also tested in:** `tests/unit/portfolio/test_ledger.py`, `tests/integration/test_instruments.py`.

## F15 — The kill switch is pressed during a partial fill

**What happens:** the remainder of the entry is cancelled. The watchdog closes what was filled.
The final position is zero. The comparison with the broker is clean.

**Also tested in:** `tests/scenario/test_emergencies.py::test_f15_the_kill_switch_during_a_partial_fill`.

## F16 — Disk is nearly full

**What happens:** the health check reports `DISK_LOW`. Logs are limited to 5 files × 20 MB per service
in the Docker Compose configuration, so they cannot fill the disk. The database and the simulated broker
files are not trimmed.

**What you must do:** watch the disk on the server. Set up an outside monitor that checks the health
endpoint. If the disk is full, delete old backup copies first (the newest one is enough), then old
Docker images.

**Also tested in:** `tests/integration/test_emergency.py::test_the_disk_counts_until_the_database_knows_it`.

## F17 — A futures contract nears its last trading day

**What happens:** futures are blocked until `futures_confirmed` is set to `true` in
`config/risk_limits.toml`. A strategy can use `days_to_expiry` as an exit condition to leave
before expiry. The app does not close a future automatically on the last day.

**What you must do:** if you trade futures, set the exit condition to leave at least 2 days before
the last trading day. Interactive Brokers closes physical-delivery futures 2 business days before
the first notice day (longs) or 2 days before the last trading day (shorts). Financial futures
(such as the E-mini S&P 500) do not deliver, but the broker still increases the margin near expiry.

Sources: [IBKR Futures Close Out](https://www.interactivebrokers.com/support/faq/content/ibkrs-futures-close-out-policies-34482848),
[CME E-mini S&P 500 Specs](https://cmegroup.com/trading/equity-index/us-index/e-mini-sandp500_contract_specifications.html).
