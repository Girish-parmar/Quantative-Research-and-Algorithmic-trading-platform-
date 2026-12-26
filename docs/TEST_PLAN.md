# Test plan for the web application

## 1. Test layers

| Layer | Folder | What it proves |
|---|---|---|
| Unit | `backend/tests/unit/` | Each rule and calculation |
| Golden | `backend/tests/golden/` | Results equal answers worked out by hand |
| Contract | `backend/tests/contract/` | Every broker adapter behaves the same way |
| Integration | `backend/tests/integration/` | Database, Redis and API work together |
| Scenario | `backend/tests/scenario/` | The system stays safe when things fail |
| Browser | `frontend/tests/e2e/` | A person can complete each journey |

Normal tests never use a network, a real key or a real broker. Integration and browser tests start their own temporary PostgreSQL and Redis, plus the simulated broker, through Docker Compose. The commands are `uv run pytest` in `backend/` and `npm run lint`, `npm run build` and `npm run test:e2e` in `frontend/`. The CI file uses these exact names. Paper-account tests are separate and run only when you ask.

Coverage target: 95% of branches in `risk`, `orders`, `portfolio`, `emergency` and `validation`, and 85% elsewhere. Coverage shows what ran, not that it is right.

## 2. Browser journeys

| No. | Journey | Must be true at the end |
|---|---|---|
| J01 | Sign in with the second factor, then sign out | The old session no longer works |
| J02 | A viewer tries to trade, using the screen and a direct request | Both are refused |
| J03 | Connect a paper broker account | The key is never shown again |
| J04 | Import a price file with planted errors | Each error is listed; bad data is not used |
| J05 | Create an indicator and preview it | One that uses the future is refused |
| J06 | Build a strategy with entry, exit and adjustment | It reopens exactly the same |
| J07 | Enter a parameter outside its range | A clear message beside the field |
| J08 | Run a scan | Matches the strategy engine's answer |
| J09 | Open the options analytics | Data date and delay are visible; missing is not zero |
| J10 | Run a backtest | Costs, trades and trial count are shown |
| J11 | Optimize, then try the final test twice | The second try is refused |
| J12 | Start a validated strategy on paper | A signal becomes a fill and appears in the portfolio |
| J13 | Approve an order, clicking twice | One order is sent |
| J14 | Approve an order after the price moved too far | Risk refuses it |
| J15 | Pass the daily loss limit | New entries stop; exits still work |
| J16 | Press the emergency button on every page | Entries stop within 2 seconds in the test system |
| J17 | Lose the live connection | A warning shows, then the correct state returns |
| J18 | Train a model and attach it as a signal | It cannot send an order |
| J19 | Look for live trading before T105 | It cannot be turned on from the screen |
| J20 | Read trade analytics | Totals equal the ledger |

Test in Chromium for every change. Before release, also test Firefox, WebKit, a 390-pixel phone width and a 1440-pixel desktop.

## 3. Failure drills

| No. | Failure | Safe result |
|---|---|---|
| F01 | The broker accepts an order, but the reply is lost | Order becomes `UNKNOWN`, is found by ID, and no second order is sent |
| F02 | The same fill arrives twice | Counted once |
| F03 | A fill arrives before the acceptance | Final position is right |
| F04 | The trader stops between saving and sending | After restart, one order or none, never two |
| F05 | Prices stop while a position is open | No new entries; an alert; exits follow the no-price rule |
| F06 | One leg of a spread fills on a broker without combined orders | The missing leg is completed or the filled leg closed, within limits |
| F07 | IB Gateway restarts or needs its weekly login | Alert, reconnect, reconcile, and only then trade |
| F08 | The database stops | No new order; the watchdog can still cancel |
| F09 | Redis stops | Processes pause and recover without losing events |
| F10 | You trade by hand in the broker's own app | The difference is found and entries pause |
| F11 | An option is assigned overnight | Shares and cash are right the next morning |
| F12 | The clock changes for daylight saving, or the market closes early | Sessions are right |
| F13 | A fast price fall with wide spreads | No order beyond the price limits |
| F14 | A split or an option contract adjustment | Quantity, cost and past data stay consistent |
| F15 | The kill switch is pressed during a partial fill | The remainder is cancelled and the position is right |
| F16 | Disk is nearly full | Alert before writing fails; logs are trimmed, records are not |
| F17 | A futures contract nears its last trading day | Closed or rolled as set; never carried into delivery |

## 4. Accuracy checks for research

1. **Known answers:** small price tables worked out by hand.
2. **Cut-data test:** results up to a date do not change when later data is added.
3. **Two engines:** the fast and event versions agree when costs are zero.
4. **Random data:** 200 random series pass the gates no more than 5% of the time.
5. **Planted edge:** a series with a known strong edge passes.
6. **Walk-forward and purged splits:** no answer overlaps the test period.
7. **Deflated Sharpe and overfitting probability:** both use the full trial count.
8. **Cost stress:** results at zero, one, two and three times costs.
9. **Block bootstrap:** a range of outcomes, not a single number.
10. **Backtest against paper:** compare each trade's time, price and quantity.

## 5. Security tests

- Try every route without login, as a viewer, as a trader and as the owner.
- Change IDs in requests to reach another person's data.
- Send SQL, scripts and very long text in every input.
- Check login limits, session expiry, cross-site requests and secure cookies.
- Search code, logs, browser storage and built files for planted secrets.
- Try to reach files or the network from formulas and custom indicators.
- Scan dependencies and containers for known problems.

## 6. Speed and accessibility

- Dashboard ready within 2.5 seconds on a normal connection *(my choice)*.
- 500 instruments updating once a second without freezing the page.
- Everything works by keyboard, text contrast meets WCAG 2.2 AA, and colour is never the only signal for profit, loss or risk.

## 7. Release list before live trading

- [ ] All tasks to T104 are done and the audit passes with your seal
- [ ] All journeys and failure drills passed on the version to be released
- [ ] 60 trading days on paper, with no unexplained difference
- [ ] Restore from backup was tested
- [ ] No open critical or high error
- [ ] You checked the limits in `risk_limits.toml`
- [ ] Your bank and broker confirmed that you may trade options and futures from your country
- [ ] You know the broker's emergency phone number
- [ ] You start with the smallest possible size, and approve each order

Passing every test does not mean a strategy will be profitable.
