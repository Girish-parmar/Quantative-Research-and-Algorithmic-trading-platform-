# Low-level design

This file fixes the important interfaces, states and tables. Code may add private helpers, but it may not change these meanings.

## 1. Principles

- **One job per class.** Each module has one reason to change.
- **Depend on interfaces.** Business code uses `ports.py`. Real brokers and databases are plugged in by `apps/wiring.py`.
- **Add, don't edit.** A new broker, indicator, risk rule or alert channel is a new class registered in a list.
- **One engine.** Backtest, paper and live use the same strategy, sizing, risk and order code. Only the clock, data source and broker differ.
- **Refuse when unsure.** Missing data, an unknown state or a failed rule means no new entry.
- **Events are facts.** They are saved with the database change in one transaction, then published. Handlers must accept the same event twice.

| Pattern | Where |
|---|---|
| Adapter | Brokers, data providers, alert channels |
| Strategy | Sizing, slippage, execution methods |
| Chain of rules | Risk |
| State machine | Orders, strategies, broker connection |
| Repository | Every module with tables |
| Outbox | Publishing events safely |
| Circuit breaker | Calls to brokers and data providers |

## 2. Main types (`core/domain.py`)

```python
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID


class Mode(StrEnum):
    BACKTEST = "backtest"
    PAPER = "paper"
    LIVE = "live"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class Signal:
    strategy_version_id: UUID
    instrument_id: UUID
    value: Decimal            # -1 to 1; 0 means no view
    known_at: datetime        # when every input was available
    expires_at: datetime
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Leg:
    instrument_id: UUID
    side: Side
    quantity: Decimal
    opens_position: bool


@dataclass(frozen=True, slots=True)
class OrderIntent:
    intent_id: UUID           # also the source of the client order ID
    account_id: UUID
    strategy_version_id: UUID
    mode: Mode
    legs: tuple[Leg, ...]
    limit_price: Decimal | None   # net price for several legs
    purpose: str              # entry, adjustment, exit, universal_exit or emergency
    created_at: datetime
    trace_id: str


@dataclass(frozen=True, slots=True)
class Fill:
    broker_fill_id: str       # unique within a broker account
    client_order_id: str
    instrument_id: UUID
    side: Side
    quantity: Decimal
    price: Decimal
    fees: Decimal | None      # None until the broker reports them
    filled_at: datetime
```

Every bar has `start`, `end` and `available_at`. Every fact from outside has `available_at`. Queries always take `as_of` and return only rows with `available_at <= as_of`.

## 3. Main interfaces

```python
from collections.abc import AsyncIterator, Sequence
from typing import Protocol


class BrokerPort(Protocol):
    async def capabilities(self, account_id) -> "Capabilities": ...
    async def submit(self, order: "ApprovedOrder", client_order_id: str) -> "Submission": ...
    async def find(self, client_order_id: str) -> "BrokerOrder | None": ...
    async def reduce_position(self, account_id, instrument_id, quantity, limit) -> "Submission": ...
    async def cancel(self, client_order_id: str) -> None: ...
    async def cancel_all(self, account_id) -> None: ...
    async def replace(self, client_order_id: str, new_limit) -> "Submission": ...
    async def open_orders(self, account_id) -> Sequence["BrokerOrder"]: ...
    async def positions(self, account_id) -> Sequence["BrokerPosition"]: ...
    async def account(self, account_id) -> "BrokerAccount": ...
    def updates(self, account_id) -> AsyncIterator["BrokerUpdate"]: ...


class RiskRule(Protocol):
    name: str
    def check(self, intent: "OrderIntent", snapshot: "RiskSnapshot") -> "RuleResult": ...


class Sizer(Protocol):
    def size(self, signal: "Signal", snapshot: "SizingSnapshot") -> "Decimal": ...


class Indicator(Protocol):
    name: str
    version: str
    warmup_bars: int
    def compute(self, bars, parameters): ...    # may use only bars passed in


class SignalSource(Protocol):                   # rules and models both use this
    def signal(self, instrument_id, as_of) -> "Signal | None": ...


class Clock(Protocol):
    def now(self): ...
```

`submit` accepts only `ApprovedOrder`. Only the risk service can create that object, and it contains the decision ID, the approved quantity and an expiry of a few seconds. The router checks all three again.

`reduce_position` is for the emergency module only. The adapter reads the broker's own position first, and refuses any quantity that would increase it or cross zero.

## 4. Order states

```
CREATED -> RISK_REFUSED
CREATED -> APPROVED -> WAITING_FOR_OWNER -> SUBMITTING
           APPROVED -> SUBMITTING
WAITING_FOR_OWNER -> RISK_REFUSED | DECLINED | EXPIRED
SUBMITTING -> ACCEPTED | REJECTED | UNKNOWN
UNKNOWN -> ACCEPTED | PARTLY_FILLED | FILLED | CANCELLED | REJECTED | EXPIRED | NOT_RECEIVED
ACCEPTED -> PARTLY_FILLED | FILLED | CANCEL_REQUESTED | CANCELLED | REJECTED | EXPIRED
PARTLY_FILLED -> PARTLY_FILLED | FILLED | CANCEL_REQUESTED | CANCELLED | EXPIRED
CANCEL_REQUESTED -> PARTLY_FILLED | FILLED | CANCELLED | EXPIRED
```

- `UNKNOWN` follows a timeout. The router calls `find`. It never submits again while the state is unknown.
- `NOT_RECEIVED` is allowed only after the broker says the ID does not exist, on two checks at least 10 seconds apart. A new order then needs a new risk decision.
- A fill can arrive after a cancel request, or before the acceptance message. Both are normal.
- After the owner approves an order, risk runs again with fresh prices.

## 5. Strategy format

A strategy has one or more sets. Each set has entry, adjustment and exit rules. A universal exit closes everything.

```json
{
  "schema_version": 1,
  "name": "Example only, not a recommendation",
  "universe": ["SPY"],
  "timeframe": "1d",
  "parameters": {
    "fast": {"type": "int", "default": 20, "min": 5, "max": 50, "step": 5},
    "slow": {"type": "int", "default": 100, "min": 60, "max": 200, "step": 20}
  },
  "sets": [
    {
      "id": "trend",
      "entry": {"all": [{"left": {"indicator": "sma", "period": "$fast"}, "op": ">", "right": {"indicator": "sma", "period": "$slow"}}]},
      "legs": [{"kind": "share", "side": "buy"}],
      "sizing": {"method": "volatility_target", "target": 0.10},
      "adjustments": [
        {"id": "reduce", "mode": "once", "when": {"left": {"measure": "position_loss_pct"}, "op": ">=", "right": 0.03}, "action": {"type": "reduce", "fraction": 0.5}}
      ],
      "exit": {"any": [{"left": {"indicator": "sma", "period": "$fast"}, "op": "<", "right": {"indicator": "sma", "period": "$slow"}}]}
    }
  ],
  "universal_exit": {"any": [{"left": {"measure": "strategy_loss_pct"}, "op": ">=", "right": 0.05}]},
  "execution": {"method": "limit_chase", "max_revisions": 3, "seconds_between": 5, "final_action": "cancel"},
  "limits": {"max_entries_per_day": 1, "on_order_error": "exit_and_pause"}
}
```

**Order of checks at each event:** emergency state, universal exit, set exit, adjustment, entry. Only one of them can act on a position in one cycle.

**Option legs** choose contracts by rule, for example days to expiry and delta, not by a fixed symbol. Each choice is saved with the prices used.

**Approval states:** draft, tested, validated, paper, awaiting approval, live, paused, retired. A version is never edited after it leaves draft. A change creates a new version, which starts again at draft.

## 6. Risk decision

Risk receives the intent and one snapshot: positions, working orders, cash, prices, limits, events and data age. It returns `allow`, `shrink` or `refuse`, with the result of every rule.

- Rules run in a fixed order. The smallest allowed quantity wins.
- A rule that raises an error means refuse.
- Working orders count as if they were already filled.
- One decision at a time is made for each account, using a database lock. Two strategies cannot spend the same cash.
- An order that only reduces risk skips loss and exposure limits. It still needs a valid price, quantity and position.
- A multi-leg order counts as reducing only if the worst-case loss and every net short leg become smaller.
- Sizing chooses a quantity. Risk can only keep or reduce it. The two modules never share code for limits.

## 7. Broker differences

| Point | Alpaca | Interactive Brokers |
|---|---|---|
| Use here | US shares, ETFs and options | US shares, options and futures |
| Futures | Not offered in this design | Yes, if your account allows it |
| Connection | HTTPS and WebSocket | IB Gateway, a separate program that must stay logged in |
| Client order ID | `client_order_id` | Put our ID in `orderRef`, and store their order IDs |
| Requests | [200 historical calls a minute](https://docs.alpaca.markets/us/docs/about-market-data-api.md) on the free data plan | [50 requests a second](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations.md) with the default 100 data lines |
| Login | API keys | [Restart settings and a weekly login](https://www.interactivebrokers.com/docs/tws-api/doc/tws-settings/daily-weekly-reauthentication.md) that starts on Monday |
| Option history | [From February 2024](https://docs.alpaca.markets/us/docs/historical-option-data) | [Not available for expired options](https://interactivebrokers.github.io/tws-api/historical_limitations.html) |
| Option assignment | [Must be polled](https://docs.alpaca.markets/us/docs/options-trading) | Read from positions and executions |

`capabilities()` reports what the actual account may do. Never assume it from this table. Python libraries: `alpaca-py` and `ib_async`. Check their versions and licences at T001.

## 8. Main tables

| Table | Important columns and rules |
|---|---|
| `users`, `sessions`, `roles` | Password stored with Argon2id; session can be ended from the server |
| `broker_accounts` | Broker, mode, encrypted secret, capabilities; paper and live are separate rows |
| `instruments`, `broker_symbols` | Type, exchange, currency, multiplier, tick, expiry, strike, right; valid-from and valid-to |
| `strategies`, `strategy_versions` | Version content is unchangeable and has a hash |
| `parameter_sets` | Belongs to one strategy version |
| `deployments` | Strategy version, account, mode, state, owner approval |
| `signals`, `intents`, `risk_decisions` | Linked by trace ID; never updated |
| `orders` | `client_order_id` is unique; state and version number for safe updates |
| `order_events` | Every message received; unique broker event ID |
| `fills` | Unique on broker account and broker fill ID |
| `ledger_entries` | Append-only; entries in one transaction add up to zero per currency |
| `positions` | A calculated copy of the ledger; can be rebuilt |
| `backtests`, `trials`, `holdout_locks` | Data hash, code version, parameters and result; trials are never deleted |
| `models` | Training period, data hash, features and state |
| `alerts`, `errors` | Error fingerprint, count, first and last seen |
| `outbox`, `processed_events` | Safe publishing, and a check that each handler runs once |
| `audit_events` | Append-only; the app's database user cannot update or delete |

Use `timestamptz` for time and `numeric` for money and quantity. Prices and bars for research live in Parquet, divided by market, type, timeframe and date.

## 9. Errors in the API

Every failed request returns the same shape. It never includes a stack trace or a secret.

```json
{"code": "RISK_REFUSED", "message": "This order would pass your daily loss limit.", "action": "Reduce the size or wait until tomorrow.", "trace_id": "01J...", "retryable": false}
```

## 10. Middleware order

1. Trace ID. 2. Error handler. 3. Request size limit. 4. Secure headers and allowed origins. 5. Login session. 6. Rate limit. 7. Cross-site request check. 8. Permission check on the route. 9. Audit record for sensitive actions.

Browser login uses a secure, HTTP-only cookie. Live updates use one WebSocket with numbered messages. If a number is missing, the screen reloads the full state.

## 11. Main routes

| Route group | Notes |
|---|---|
| `/api/v1/auth`, `/users`, `/settings` | Login, people and settings |
| `/api/v1/brokers`, `/instruments`, `/data`, `/events` | Connections and data |
| `/api/v1/indicators`, `/parameters`, `/strategies`, `/scans` | Building |
| `/api/v1/analytics` | Every reply has `as_of`, `source` and `delayed` |
| `/api/v1/backtests`, `/optimizations`, `/models` | Returns a job ID; progress comes by WebSocket |
| `/api/v1/portfolio`, `/performance`, `/orders`, `/risk` | Trading |
| `/api/v1/emergency` | Works for the owner even when other routes are limited |
| `/api/v1/health` | Public part says only "ok" or "not ok" |

Requests that create an order or a deployment need an `Idempotency-Key`.

## 12. Emergency levels

| Level | Action | How it starts |
|---|---|---|
| 1. Pause | Stop new entries; exits continue | You, or an automatic rule |
| 2. Cancel | Level 1, and cancel working entry orders. Protective exits stay | You, or an automatic rule |
| 3. Flatten | Level 2, then close positions with controlled limit orders | You only, by default |
| 4. Lockout | Disconnect the broker and require a new login | You only |

- The watchdog runs as a separate process with its own broker connection (for Interactive Brokers, a separate client ID and, if possible, a second IB Gateway) and its own copy of the last emergency state on disk.
- If the trader's heartbeat stops for 30 seconds, the watchdog moves to level 2 and alerts you.
- Flatten calculates quantities from the broker's own positions, cancels first, waits for confirmation, and never crosses through zero.
- Going back to normal needs you, a clean reconciliation and a written reason.
- If the broker itself is unreachable, software cannot close a position. The runbook gives the broker's phone number and website, which you fill in.

## 13. Reconciliation

Run it at start, after every reconnect, every five minutes in market hours, and after the close. Compare orders, fills, positions and cash. The broker is right about what it holds. Our ledger is never silently overwritten: a difference creates an error, pauses new entries, and needs a recorded correction.

## 14. Safe custom code

Formulas use a small fixed grammar. Python indicators and strategies run in a separate process with no network, no secrets, a read-only file system, and limits on memory and time. A process limit alone is not a full security barrier, so custom Python is allowed only for the owner, never for other users.
