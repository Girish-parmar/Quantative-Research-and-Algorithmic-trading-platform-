# Error tracing and improvement

## 1. Follow one action from click to fill

Every action gets a `trace_id`. It travels through the screen, API, strategy, risk decision, order, broker message and ledger. Searching one ID shows the whole story in time order.

Each log line is JSON with: time, level, module, event name, `trace_id`, error code, account ID, strategy version, order ID, mode, code version and duration. Passwords, keys, tokens and full account numbers are removed before writing.

## 2. Error families

| Family | Example codes | What the system does |
|---|---|---|
| `INPUT` | `INPUT_INVALID`, `PARAM_OUT_OF_RANGE` | Refuse and explain |
| `ACCESS` | `ACCESS_DENIED`, `LOGIN_EXPIRED` | Refuse and record |
| `DATA` | `DATA_STALE`, `DATA_GAP`, `DATA_BAD_PRICE` | Block new entries that need this data |
| `RISK` | `RISK_REFUSED`, `RISK_RULE_FAILED` | Refuse the order |
| `BROKER` | `BROKER_DOWN`, `BROKER_REJECTED`, `BROKER_RATE_LIMIT`, `BROKER_LOGIN_NEEDED` | Slow down, alert, reconcile after reconnect |
| `ORDER` | `ORDER_UNKNOWN`, `ORDER_DUPLICATE` | Ask the broker; never send again blindly |
| `LEDGER` | `LEDGER_MISMATCH` | Pause new entries on the account; critical alert |
| `RESEARCH` | `LOOK_AHEAD`, `HOLDOUT_USED` | Stop the run |
| `MODEL` | `MODEL_LATE`, `MODEL_DRIFT` | Give no signal |
| `SYSTEM` | `DISK_LOW`, `CLOCK_DRIFT`, `PROCESS_STOPPED` | Alert; pause trading if safety is affected |

## 3. Severity

| Level | Meaning | Response |
|---|---|---|
| Critical | Money or positions may be wrong, or the emergency system is not working | Pause entries now, alert on two channels, repeat until you accept it |
| High | Trading is blocked or data is unreliable | Alert at once |
| Medium | One feature fails; trading is safe | Daily summary |
| Low | Small problem | Weekly list |

## 4. Retry rules

| Call | Retry? |
|---|---|
| Read data | Yes. Wait 1, 2, 4, then 8 seconds with a small random addition, at most 5 tries |
| Cancel an order | Yes, after checking its state |
| Submit an order | **Never automatically.** Mark it `UNKNOWN` and look it up by client order ID |
| Rejected or refused | No. The same request will fail again |
| Rate limit | Wait as long as the broker asks. Keep space for cancels and exits |

After 5 failures in a row, the circuit breaker stops calls for 30 seconds and then tries once.

## 5. Fixing an error

1. **Protect.** If money is at risk, pause first.
2. **Collect.** Save the trace ID, inputs, code version and data hash.
3. **Repeat it.** Replay the recorded events until the error happens again.
4. **Write a failing test** that shows the error.
5. **Find the cause,** not only the place where it appeared. Ask why the tests did not catch it.
6. **Fix the cause** with the smallest change.
7. **Search for the same mistake** elsewhere.
8. **Record it** in `docs/ERROR_LOG.md`.

Use this layout for each record:

```
## E-001: short title
Found: date, by whom or which check      Severity:
What happened:
Cause:
Why tests missed it:
Fix:            Test added:
Other places checked:
Status: open | fixed | watching
```

If the same cause appears twice, add an automatic check for it. If the third fix for one problem fails, stop and ask me.

## 6. Improvement cycle

**Each week,** look at repeated errors, refused orders, slow actions and the gap between expected and real slippage. Choose at most three improvements. Write each one with a measure before, a target and a measure after. If the target is missed, undo it or explain it.

**Improving a strategy is different from fixing software.** A new idea, parameter or feature is a new strategy version. It counts as a new trial and goes through all gates again. Never adjust a live strategy because of its last few trades.

## 7. Health measures

| Measure | First target *(my choice)* |
|---|---|
| Differences with the broker that nobody can explain | 0 |
| Duplicate orders | 0 |
| Signal to order sent, excluding waiting for you | 95% under 1 second |
| Price delay inside the app | 95% under 500 milliseconds |
| API reads | 95% under 300 milliseconds |
| Time to notice a stopped trader | Under 30 seconds |
| Error records with a test added | 100% |
