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
| D-021 | 2026-12-26 | Phase 2 | Phase 2 was also built without the approval lock, at the owner's request. Statuses stay "todo". | The audit tool cannot start or finish a task without `governance/lock.json`. |
| D-022 | 2026-12-26 | T056 | T056 was built in Phase 2, before T025. | T025 needs it according to the task list. |
| D-023 | 2026-12-26 | T020 | The list of permissions lives in `core/domain.py`. | Every module marks its own routes, and most modules may not import `access`. |
| D-024 | 2026-12-26 | T020 | The app uses a limited database user, `quantdesk_app`. Only migrations and backups use the owner. | Then even faulty app code cannot change the audit trail. |
| D-025 | 2026-12-26 | T020 | People join with a one-time invitation, and everybody needs a code from a phone app. | No password is ever chosen for someone else or sent to them. |
| D-026 | 2026-12-26 | T020 | Limits *(my choice)*: password of 12 characters or more, 5 wrong tries lock a login for 15 minutes, session 12 hours or 30 idle minutes, invitation 24 hours. | Starting guesses. |
| D-027 | 2026-12-26 | T020 | Each change writes two audit rows: before it runs and how it ended. | A crash halfway is still visible. Without the first row, the change does not run. |
| D-028 | 2026-12-26 | T020 | The live WebSocket still waits (see D-018). | There is nothing to send before live prices (T033). |
| D-029 | 2026-12-26 | T021 | The first owner, and an owner who lost their phone, use the command line: `python -m quantdesk.apps.api create-owner NAME` or `reset-login NAME`. | It needs access to the computer itself, so nobody can do it through the web. |
| D-030 | 2026-12-26 | T023 | Interactive Brokers instruments are found by its contract number, not by text. | Its text symbols are not unique. |
| D-031 | 2026-12-26 | T023 | Adjusted option contracts are hidden from chains unless asked for. | They deliver something unusual and are easy to price wrongly. |
| D-032 | 2026-12-26 | T024 | Formulas have no power sign and at most 500 characters and 25 levels *(my choice)*. | A short formula with powers could use all memory or time. |
| D-033 | 2026-12-26 | T056 | Critical alerts go out on every channel at once and repeat every 5 minutes until accepted *(my choice)*. Other alerts stop at the first channel that works. | The error guide asks for repeats but gives no number. |
| D-034 | 2026-12-26 | T056 | The browser channel is the inbox inside the app. Mobile alerts come through Telegram. | A true push message needs outside services and accounts. |
| D-035 | 2026-12-26 | T025 | A process counts as stopped after 30 silent seconds, checked every 10 seconds. All stopped processes are critical. | It keeps the alert within 60 seconds, also in quiet hours. |
| D-036 | 2026-12-26 | T025 | If the database is down, alerts go out with addresses kept in memory. | Otherwise the worst failure would be silent. |
| D-037 | 2026-12-26 | T025 | An error raises an alert when it is new, when it returns after an hour, or once a day while it lasts *(my choice)*. The rest is only counted. | Repeated errors must be grouped, not repeated. |
| D-038 | 2026-12-26 | T025 | A daily backup is restored into a separate database and every table is counted before it is accepted. 14 are kept *(my choice)*. | A backup that was never restored is only a hope. |
| D-039 | 2026-12-26 | T025 | Finished events are removed after 7 days, and the list of handled events after 30 *(my choice)*. An unfinished event always stays. | Closes U-006. |
| D-040 | 2026-12-26 | Phase 3 | Phase 3 is built without the approval lock, as the owner asked. T032 was done before T030, because the data checks need the trading days. | T032 needs only T023, so the task order allows it. |
| D-041 | 2026-12-26 | T032 | Trading days are calculated by rule for 2000 to 2029 and compared with the exchange's tables for [2025 to 2027](https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar-2024.pdf), [2026 to 2028](https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar-2025.pdf) and [2029](https://www.nyse.com/trade/hours-calendars). Years before 2025 are compared with the open-source package `exchange_calendars`. Other years are refused. | A wrong trading day damages every bar and signal. |
| D-042 | 2026-12-26 | T032 | A change to an event adds a new version. The old one stays, with the time it was known. | A backtest must see what was known then, also when a date moved later. |
| D-043 | 2026-12-26 | T032 | A closure that is announced later, such as a day of mourning, is entered as a market-wide halt. | It blocks trading at once, without new code. |
| D-044 | 2026-12-26 | T030 | Trading days, sessions and bar times are shared types in `core/domain.py`. | History, live prices and replay must cut bars in exactly the same way. |
| D-045 | 2026-12-26 | T030 | Every saved file is named after its fingerprint and checked at each read. New data adds a version; old versions stay readable. | A changed file is noticed, and an old result can be repeated. |
| D-046 | 2026-12-26 | T030 | Data checks *(my choice)*: a move above 30% that stays, a move above 20% that comes straight back, or 20 equal bars need a written reason. Errors are never accepted. Options skip these three. | Real splits exist, so a person decides. Option prices really do jump. |
| D-047 | 2026-12-26 | T030 | Missing bars are counted and shown with every answer. They are never filled. | A share that did not trade also has no bar, so a gap alone is not an error. |
| D-048 | 2026-12-26 | T030 | Only regular trading hours are stored. | The two brokers treat the hours before and after differently. |
| D-049 | 2026-12-26 | T031 | Alpaca's past prices are read with plain web requests, not with its Python library. | The library turns prices into inexact numbers and waits in a way that blocks the whole program. |
| D-050 | 2026-12-26 | T031 | Alpaca bars are stored as "raw" and Interactive Brokers bars as "split", because its TRADES prices are [already adjusted for splits](https://interactivebrokers.github.io/tws-api/historical_bars.html). The two are never mixed. | Mixing them would create false jumps. |
| D-051 | 2026-12-26 | T031 | Limits: 200 calls a minute for Alpaca. For Interactive Brokers 60 in 10 minutes, 5 in 2 seconds, and 15 seconds before the same question, for all bar sizes. | The [10-minute rule](https://interactivebrokers.github.io/tws-api/historical_limitations.html) is lifted for bars of a minute or more, but too many requests can still end the connection. |
| D-052 | 2026-12-26 | T031 | A download works in parts of a week, or a year for daily bars *(my choice)*. The scheduler runs it and continues after a stop. | At most one part is lost. |
| D-053 | 2026-12-26 | T031 | Hour bars are refused for both brokers. | Their hours do not start at 09:30, so they would not match our own bars. |
| D-054 | 2026-12-26 | T033 | A bar is finished 2 seconds after its end *(my choice)*. A trade that arrives later is left out, and a finished bar never changes. | Strategies must see the same bar every time. Such a bar can differ a little from the bar in history. |
| D-055 | 2026-12-26 | T033 | After every start or reconnect during trading hours, the missing minutes are a gap. New entries are blocked until the gap is filled from history. | Alpaca's free plan gives history only after 15 minutes, so with that plan the block lasts about 16 minutes. |
| D-056 | 2026-12-26 | T033 | A newer trade does not make an older bid and ask fresh. The age is counted from the time at the exchange. | An order uses the bid and ask. |
| D-057 | 2026-12-26 | T033 | The market data process has no price source until T064 and T065. All live prices are then "missing". | Made-up prices must never look like real ones. |
| D-058 | 2026-12-26 | T033 | `[order]` in `config/risk_limits.toml` is read at every start. A setting or variable cannot replace it. | Only the owner changes the limits. |
| D-059 | 2026-12-26 | T034 | Each order's costs name the fees that are missing and the fees that are guessed. A missing fee is never counted as zero in silence. | Interactive Brokers' exchange fees and options regulatory fee depend on the exchange and could not be read. |
| D-060 | 2026-12-26 | T034 | For a day before the first known rate, the first known rate is used and marked "guessed". A rate that was last checked more than 92 days ago is also marked *(my choice)*. | Old tests need a cost, and brokers change prices without notice. |
| D-061 | 2026-12-26 | T034 | Interactive Brokers shares use the fixed plan, and options the lowest volume (up to 10,000 contracts a month). | It is the simplest plan, and it is not too cheap for a small account. |
| D-062 | 2026-12-26 | T034 | Index options (SPX, VIX and others) are refused for Alpaca. | They have their own price list, and indexes are not in our instrument list. |
| D-063 | 2026-12-26 | T034 | Alpaca rounds each kind of fee up once a day per account. So a day's total is worked out from all its orders together, not order by order. | [Alpaca's rule](https://docs.alpaca.markets/us/docs/regulatory-fees). |
| D-064 | 2026-12-27 | T035 | The liquidity limits stop new entries. Closing a position needs only a real price: a bid to sell, an ask to buy back. If the volume is not known, only half the spread is counted and the answer says so. | A way out must never be blocked by a missing number. |
| D-065 | 2026-12-27 | T035 | Buying an option without a bid is refused too. | It could never be sold again. |
| D-066 | 2026-12-27 | T035 | The strength `k` is fitted per kind of instrument and per mode, from the newest 1,000 fills *(my choice)*. Paper fills can raise it above 1 but never lower it. | A paper fill moves no market, so it cannot prove that trading is cheap. |
| D-067 | 2026-12-27 | T035 | The liquidity score is the room that is left before the nearest limit, from 1 to 0 *(my choice)*. | The specification asks for a score but gives no formula. |
| D-068 | 2026-12-27 | T040 | Custom code runs in its own process, and the Linux kernel (seccomp) refuses it every system call except calculating. If the kernel cannot do that, no custom code runs. | A design rule asks for no network, secrets or files. This adds no library and also stops direct calls to the system. |
| D-069 | 2026-12-27 | T040 | Python indicators can be saved only with the owner's system permission and a recent one-time code. Formulas need the research permission. | The low-level design allows custom Python only for the owner. |
| D-070 | 2026-12-27 | T040 | Before saving, a Python indicator is tried on made-up prices, cut at up to 300 places, with the usual, lowest and highest value of each parameter. | It catches use of the future, but it is a test and not a proof. The feature leak finder and the backtest check again on real data. |
| D-071 | 2026-12-27 | T040 | RSI, ATR and ADX begin and smooth like TA-Lib 0.8.4, the source of the reference values. VWAP starts again each UTC day. Custom code gets 10 seconds and 1 GB *(my choice)*. | Other programs start their averages in other ways, so their first values differ a little. US sessions do not cross midnight in UTC. |
| D-072 | 2026-12-27 | T041 | American options are priced with a Leisen-Reimer tree of 101 steps and a steady dividend yield. Interest and yield must be sent with the quotes; there is no default. | It agrees with QuantLib and a published table to about one cent. Single dividends are not modelled, so values near an ex-dividend day are less exact. |
| D-073 | 2026-12-27 | T041 | An option quote gives no volatility if the spread is over 50% of the price, or if half the spread moves the volatility by over 5 points. Strikes for "at the money" must be within 15% of the price, and expiries 7 to 90 days away *(my choice)*. | No value is better than a wrong value. |
| D-074 | 2026-12-27 | T041 | FRV is the HAR forecast for 21 trading days. The variance of one day is its overnight move plus its high-low range. The report shows GARCH and "same as last month" beside it, with their errors on 12 past periods they had not seen. | The specification names HAR and asks for the comparison. |
| D-075 | 2026-12-27 | T041 | A value from one trading day before the last finished one is shown as delayed. An older one gives no value *(my choice)*. | Missing or old input must give no signal. |
| D-076 | 2026-12-27 | T041 | With raw prices, days up to the newest split are left out. A fall in implied volatility gives no signal if no earnings date of the last 100 days is known *(my choice)*. | Prices before and after a split cannot be compared, and an unknown earnings date is not the same as none. |
| D-077 | 2026-12-27 | T041 | Option quotes are sent in through the app's own route for now. | Reading them from Alpaca belongs to the broker connection (T064). |
| D-078 | 2026-12-27 | T042 | Raw prices are cut at each split, and averages begin again after it. | Prices before and after a split cannot be compared, and this way cut data and the full run agree. |
| D-079 | 2026-12-27 | T042 | The feature pipeline learns only limits (0.5% at each end), averages and spreads *(my choice)*. Missing values stay missing. | More steps can be added when a model needs them (T080). |
| D-080 | 2026-12-27 | T042 | The leak finder builds the table again at 20 earlier moments. It also warns when a feature follows the next price change with a rank correlation above 0.5 *(my choice)*. | The first check finds values that change later. The second finds data that already held the answer when it arrived. Neither is a proof. |
| D-081 | 2026-12-27 | T043 | Build-up uses the total open interest over all expiries, and the price change of the underlying for calls and for puts. So +1 always means a view that the underlying rises. | A roll cannot count as new, and one meaning for all signals is needed to combine them. |
| D-082 | 2026-12-27 | T043 | The day is not clean if over 10% of the open interest has no number, or had no good quote the day before *(my choice)*. | Some far contracts never have a good quote. Without a limit, every day would fail. |
| D-083 | 2026-12-27 | T043 | Put-call ratios have no signal of their own. The person chooses "follow" or "fade" as a separate trial. | The specification does not assume a direction. |
| D-084 | 2026-12-27 | T043 | A roll means that the whole side of the next expiry grew by at least 80% of the lost amount. The nearest expiry with over two trading days left is watched *(my choice)*. | The specification says "the same amount" without a limit. |
| D-085 | 2026-12-27 | T043 | Open interest is for options only. The service and the database both refuse a value that says it was known on its own day. | Prices of futures are refused until their trading hours are set up (U-014). |
| D-086 | 2026-12-27 | T043 | How closely measures move together is shown for the three ratios. | Build-up and unwinding histories come with the backtests, where every past day is worked out (T070). |
| D-087 | 2026-12-27 | T044 | A pattern is compared with all other returns of its kind (Welch's test), not with zero. Months and expiry weeks count as one observation each. | Prices mostly rose, so a comparison with zero finds a "pattern" almost everywhere. Days inside one month are not separate proof. |
| D-088 | 2026-12-27 | T044 | The correction covers all patterns of one instrument that have enough observations, up to 24. The number is shown as `tested_together`. | The specification asks for a correction. Looking through many instruments for the best pattern is a larger search, and must count as more trials (T074). |
| D-089 | 2026-12-27 | T044 | A seasonal signal also needs an average whose 95% range does not include zero. The signal is for the next trading day. | A month that rises less than others is no reason to expect a fall. |
| D-090 | 2026-12-27 | T044 | Seasonality uses up to 20 years and rotation up to 5 *(my choice)*. A return over a split in raw prices is left out; rotation refuses such prices. Dividends count only if the chosen prices include them. | A split is no real price move. |
| D-091 | 2026-12-27 | T044 | "Buy at low" gives its signal once, on the third close in "improving". Earnings within the next 5 trading days stop it, and an unknown date gives no signal. | Trading days are the longer, safer reading of "5 days". Unknown is not the same as none. |
| D-092 | 2026-12-27 | T044 | The liquidity check of "buy at low" uses the money for one purchase (10,000 US dollars if none is given, *my choice*), the 20-day volume and the close in place of a bid and ask. | Daily prices have no bid and ask. The order check later uses the real quote. |
| D-093 | 2026-12-27 | T044 | Past "buy at low" cases are bought at the close after the signal, held for 20 trading days *(my choice)* and set against holding the benchmark. Costs are not included, and the screen says so. | The specification asks for this comparison. The full test with costs comes with the backtests (T070). |
| D-094 | 2026-12-27 | T045 | The time budget is 10 seconds for one scan of 500 instruments with daily bars *(my choice)*. No document gives a number. When the time is over, the scan keeps what is finished and names the rest. | A result that hides missing instruments would look complete. |
| D-095 | 2026-12-27 | T045 | An answer is true, false or unknown. Unknown (no, few or old prices, a missing measure) never counts as true, and the reason is shown. | Missing data must not start a trade. |
| D-096 | 2026-12-27 | T045 | Scans and strategies use the same class, `ConditionEngine`. It always uses the same number of last bars, and fixes the version of every indicator. T052 must use it too. | A smoothed average depends on its first bar, so two histories of different length would give two answers. |
| D-097 | 2026-12-27 | T045 | The condition format also has `price` (open, high, low, close, volume), and `crosses_above` and `crosses_below`. | "Price above its average" and "crosses" are basic rules, and the design document shows only examples. |
| D-098 | 2026-12-27 | T045 | Prices may be at most one finished bar old; the answer is then marked as delayed. Raw prices from before a split are left out. | The same rule as in the other analytics. |
| D-099 | 2026-12-27 | T045 | Slow measures are read last, and only where they can still change the answer. Results are not stored: the same scan with the same `as_of` can be run again. | It saves time without changing any answer. |
| D-100 | 2026-12-27 | T045 | History, instruments and market events each got one function that answers for many instruments at once. Tests compare them with the single ones, value by value. | One by one, 500 instruments took over 10 seconds. The prices in both ways are exactly the same numbers. |
| D-101 | 2026-12-27 | T050 | Sizing gives whole shares or contracts, rounded down. Any missing or impossible number gives zero with a reason. | A guess could make an order too large. |
| D-102 | 2026-12-27 | T050 | Highest settings: volatility target 50%, risk per trade 5%, Kelly fraction 0.5 and cap 50% of equity *(my choice)*. Kelly needs 30 closed trades, the number in `gates.toml`. | Larger values are more often a typing mistake than a plan. The owner's own limits come on top and are stricter. |
| D-103 | 2026-12-27 | T050 | A short sale is sized as if it cost its full value in cash. | It is stricter than the broker, and simple to check. |
| D-104 | 2026-12-27 | T051 | The most one trade can lose, for shares without a stop, is the full price. With your 1% limit a purchase without a stop is at most 1% of the account. With a stop, the distance to the stop counts. | A stop is not a promise, but without one nothing smaller is known. |
| D-105 | 2026-12-27 | T051 | Working orders are looked at twice, as filled and as not filled, and the worse case counts. A working exit never makes room. | An order may never fill. This is stricter than counting them only as filled. |
| D-106 | 2026-12-27 | T051 | An order only reduces risk if every leg closes something and the worst outcome does not get worse. Selling shares that cover a sold call is therefore new risk. Buying back a short position always reduces risk. Moving a position (a roll) is new risk. | Follows section 6 of the design, on the strict side. |
| D-107 | 2026-12-27 | T051 | An option counts by its delta times the share price, and never for less than its price. In the test of a 10% move, the worse of two estimates counts (delta with gamma, and the value at expiry), and no underlying offsets another. | No single estimate is safe for a large move. |
| D-108 | 2026-12-27 | T051 | An approval lasts 5 seconds *(my choice)* and carries a seal that only the running risk service can make. After a restart every order needs a new decision. | The design asks for a few seconds, and for approvals that no other code can make. |
| D-109 | 2026-12-27 | T051 | A rule about time or permission answers yes or no; it cannot shrink an order. Rules about size have tests for allow, shrink and refuse. | A price that is too old is not half right. |
| D-110 | 2026-12-27 | T051 | The limit price must be within 2% of the middle price for exits too, on both sides. Shares and options in one order are refused, because their net price is not clear. Limits stay in the owner's file: no web route changes them. | Rules of the owner's file. In a fast market an exit may need a new price every few seconds. |
| D-111 | 2026-12-27 | T052 | Every change of a strategy is saved as a new version, also a change of a draft. Nothing is ever edited, and the database refuses it. | Simpler and safer than a draft that can change. The version number shows how many tries there were. |
| D-112 | 2026-12-27 | T052 | A person cannot say that a version is tested, validated or ready for approval. A saved test result must show it. Backtests and validation come in T070 and T071, so until then every version stays a draft. | The approval states would mean nothing without proof. |
| D-113 | 2026-12-27 | T052 | A step is saved before an order is made, with a key that the database accepts only once. The ID of the step becomes the ID of the order intent. | So "repair once" survives a restart and two processes. T062 uses the saved steps to find an order that was not sent. |
| D-114 | 2026-12-27 | T052 | Stop looping: `max_entries_per_day` counts all entries of the strategy on one New York day; one bar opens a position only once; there is no entry while the exit is already true. | These are the three ways a strategy can open and close again and again. |
| D-115 | 2026-12-27 | T052 | A continuous adjustment needs `max_times` (at most 20, *my choice*) and `minutes_between`. | Without limits it could trade without end. |
| D-116 | 2026-12-27 | T052 | The format also has `data`, `events`, and `stop_loss_pct` for each set. New measures: position and strategy loss and profit, days held, days to expiry. A loss is a number above zero: 0.03 is 3%. | The design shows an example, not the full format. Risk per trade needs a stop. |
| D-117 | 2026-12-27 | T052 | If the universal exit cannot be checked, there are no new entries. An unknown event date blocks entries, and never closes a position. | Unknown must not start anything. |
| D-118 | 2026-12-27 | T052 | A strategy in Python is a function that says `entry` and `exit` for each bar. It is saved as custom code with these two outputs, and runs in the closed process of T040. Only the owner may save one. | The same barrier, the same test for looking ahead, and no way to place an order. |
| D-119 | 2026-12-27 | T052 | A paused or retired version still closes and reduces its open positions. | A pause must not leave a position without its exit. |
| D-120 | 2026-12-27 | T052 | An option is chosen by the nearest delta, then the days nearest to the middle of the range. It needs a bid above zero, an ask and a delta. Until a broker is connected (T064) no contract is chosen. | The design asks for a rule and not a fixed symbol. |
| D-121 | 2026-12-27 | T053 | The profit of a sale uses the average cost, separately for each strategy version. | Simple, and it does not depend on which share is sold. It is not a tax report: US tax uses single lots. |
| D-122 | 2026-12-27 | T053 | Amounts are rounded to ten decimals. Closing a position takes all of the cost that is left. The database also refuses a change whose two sides are not equal. | So nothing small stays behind, and a mistake in the code cannot save a wrong ledger. |
| D-123 | 2026-12-27 | T053 | With an assignment or exercise the option closes at zero, so its premium is profit or loss at once, and the shares move at the strike price. | The total is right. A tax report may divide it differently. |
| D-124 | 2026-12-27 | T053 | A contract that was changed by a split cannot be assigned by a formula. It needs a correction by the owner. | It delivers something unusual, and a guess would be wrong. |
| D-125 | 2026-12-27 | T053 | The profit of a future goes into cash when it is closed. Until then it is open profit. | A broker pays it every day. The account value is the same, only the cash differs until the position is closed. T061 must allow for this when it compares cash. |
| D-126 | 2026-12-27 | T053 | One price is missing: the account value is unknown. A price from a closed market is used, and its time is shown. | A part must never look like the whole. |
| D-127 | 2026-12-27 | T053 | A broker fill that comes again with other numbers is an error and changes nothing. Missing fees are counted and shown until they are known. | Broker messages can repeat. Pausing the account and the critical alert follow in T061, which compares our records with the broker. |
| D-128 | 2026-12-27 | T053 | Only paper accounts and US dollars. Both are refused otherwise. | Rule 1 and the present scope. |
| D-129 | 2026-12-27 | T055 | A trade goes from the first fill of a strategy step until nothing is held. Adjustments and assignments belong to it. Its result is the money it brought minus the money it took. | So a repaired trade counts once and not three times, and all trades together are exactly the profit of the account. |
| D-130 | 2026-12-27 | T055 | A deposit counts from the start of the day, a withdrawal leaves at its end. Neither is a profit. | A usual rule for returns with one value a day. |
| D-131 | 2026-12-27 | T055 | Evidence is "weak" with fewer than 30 closed trades or a t-value under 2 (both from `gates.toml`), and for returns with fewer than 252 days or a Sharpe range that contains zero. The best label is "enough for tests". | The numbers alone never prove a strategy. T071 decides. |
| D-132 | 2026-12-27 | T055 | No yearly return under 126 days and no value at risk under 100 days (*my choice*). | A few days would give absurd numbers. |
| D-133 | 2026-12-27 | T055 | The range of the Sharpe ratio uses the formula of Lo (2002) for independent days. The risk-free rate is 0 unless another is asked for, and it is shown. | T071 adds the deflated Sharpe ratio and a bootstrap for days that depend on each other. |
| D-134 | 2026-12-27 | T055 | The account is valued once for each trading day, from 15 minutes after the close until the next open. A missed day is not filled in later. | A value that was not seen is not invented. |
| D-135 | 2026-12-27 | T055 | The best and worst moment come from saved minute bars. With several legs only closing prices are used. | The highs of two legs were not at the same moment. |
| D-136 | 2026-12-27 | T055 | The split by Greek is ready as a calculation, but the screens cannot show it until a broker gives option prices (T064). | Without Greeks of real positions there is nothing to split. |
| D-137 | 2026-12-27 | T053, T056 | A broker message that does not fit the ledger, and positions that differ from the ledger, give a critical alert. If a person repeats a reference with other numbers it is an ordinary input error. | The error guide asks for a critical alert on `LEDGER_MISMATCH`. |
| D-138 | 2026-12-27 | T056 | T056 was built in Phase 2, because T025 needed it. In Phase 5 it was checked again, and a test was added for a channel that fails in an unexpected way. | Nothing had to be built twice. |
| D-139 | 2026-12-27 | T060 | The broker interface has three additions to the design: `reduce_position` takes a client order ID, `fills` returns the trades since a time, and `close` ends the connection. `replace` returns the same order. | A lost reply to an emergency order can then be looked up, and trades missed while disconnected can be found. |
| D-140 | 2026-12-27 | T060 | The simulated broker keeps its books in its own file (`[brokers] directory`), not in our database. A missing or broken file is an error, never an empty account. | It then behaves like a separate firm: records can be compared with it, and the watchdog can reach it while the database is down. |
| D-141 | 2026-12-27 | T060 | A simulated order is filled only by a price that arrives after it, at the other side of the spread or worse, and never beyond the offered size. An unknown size fills nothing. Every order ends the same day. | Paper results must not look better than real ones. |
| D-142 | 2026-12-27 | T060 | Simulated trades cost Alpaca's price list, and Interactive Brokers' for futures. If the daily volume and volatility are known, our slippage model is used, otherwise only the spread. Fees are rounded for each trade. | Real accounts round once a day, so this is slightly too expensive, which is the safe side. |
| D-143 | 2026-12-27 | T060 | Prices of the legs of a combined simulated order may be at most 60 seconds apart (my choice). An error message is never counted as "the order does not exist". | Old prices would allow fills that never could happen. |
| D-144 | 2026-12-27 | T060 | Room for cancels and exits is kept in the call limit. They are also tried while other calls are paused after five failures. | An exit must not wait for a normal call. |
| D-145 | 2026-12-27 | T060 | A broker is asked before a login is saved. The database itself refuses any mode but paper. After a lockout the login is deleted. | A live account cannot be connected, also not by a mistake in the code. |
| D-146 | 2026-12-27 | T061 | An order is saved as "submitting" before it is sent. After a stop in between, the broker is asked. It is never sent again. | Safer than sending twice. |
| D-147 | 2026-12-27 | T061 | "Not received" needs two clear answers of the broker, at least 10 seconds apart. No answer is not a "no" (my choice). | One early "no" can be wrong. |
| D-148 | 2026-12-27 | T061 | New entries need a clean comparison with the broker that is not older than 15 minutes. A lost connection, an unclear order or a trade missing from the ledger also stops them. Exits stay possible (my choice of 15 minutes). | Unknown state means no new risk. |
| D-149 | 2026-12-27 | T061 | The comparison runs every 5 minutes, and every minute after a difference. It looks up to three times, 2 seconds apart, before the alarm. | A trade can happen between two questions. |
| D-150 | 2026-12-27 | T061 | Cash may differ by 1 dollar, plus 1 dollar for each trade whose fees are not known yet (my choice). | Small rounding is no alarm. |
| D-151 | 2026-12-27 | T061 | An order that we count as ended, but that is open at the broker, is reported and cancelled there. | Nobody waits for it, so it must not be filled later. |
| D-152 | 2026-12-27 | T061 | The web app only saves the wish to cancel or approve. The trading process does it at its next turn. | Only one process talks to the broker about orders. |
| D-153 | 2026-12-27 | T061 | The price of a sent order is never changed. A new price needs a cancel and a new order with a new risk decision. | Every price that reaches a broker was checked by risk. |
| D-154 | 2026-12-27 | T061 | An owner's approval counts for 5 minutes, and risk decides again after it. It applies to live orders only, which cannot be saved yet. | Prices change while a person reads. |
| D-155 | 2026-12-27 | T062 | A strategy is put on an account as a "deployment" with an amount of money. Its size is worked out from the smaller of that amount and the account. | Two strategies on one account do not both count all the money. Risk still checks the whole account. |
| D-156 | 2026-12-27 | T062 | Backtest, replay and paper use the same `Engine`. Only what is around it (prices, clock, broker, storage) changes. | A backtest that uses other code proves nothing about trading. A test compares every order. |
| D-157 | 2026-12-27 | T062 | The ID of a step becomes the ID of its order. Unfinished steps are taken up again after a restart if they are at most one minute old. | A second try finds the first order. An older entry would use an old reason. |
| D-158 | 2026-12-27 | T062 | The engine looks at the rules every 5 seconds. An entry waits 60 seconds, an exit 15 seconds and is then priced again. (my choice) | Exits matter more than a good price. Every new price still has to pass risk. |
| D-159 | 2026-12-27 | T062 | After exits that fail, the pause doubles from 15 seconds to 5 minutes. After the third one a person is told. (my choice) | Repeating an order that is refused does not help, and hides the problem. |
| D-160 | 2026-12-27 | T062 | While a trade is not in the ledger yet, its position gets no new order and the account no new entry. | A second sale would make a short position. |
| D-161 | 2026-12-27 | T062 | A part to close is rounded up, a part to add is rounded down. A roll has at most 4 legs in one order. | Closing protects, adding does not. Four legs is the most that both brokers are planned with (to be checked in T064 and T065). |
| D-162 | 2026-12-27 | T062 | Shares that come from an assignment are closed in their own order, short positions first. | Shares and options have different multipliers, and a short position has the larger risk. |
| D-163 | 2026-12-27 | T062 | Each account has its own trading process and a lock in the database. If the lock is lost, the process ends and is started again. | Two processes on one account could trade twice. One broken account does not stop another. |
| D-164 | 2026-12-27 | T062 | After every new connection to a broker the records are compared before new entries, also right after a restart. | Something can happen while nobody listens. |
| D-165 | 2026-12-27 | T063 | The level is kept in the database and in a small file for each account on a disk of the watchdog. The higher one counts, as long as the database does not know what is on the disk. | The kill switch has to work when the application and the database are down. |
| D-166 | 2026-12-27 | T063 | The watchdog keeps an encrypted copy of the broker login, the names of the instruments, the phone number of the broker and the addresses for alerts. A lockout deletes the login there at once. | Without the database it could otherwise not reach the broker or a person. |
| D-167 | 2026-12-27 | T063 | Pause and cancel need the right to trade. Flatten, lockout and the way back need the right to manage brokers and a recent code. On the command line of the computer no code is asked, but `--yes`. | Stopping must be easy. Closing everything costs money and must not happen by accident. |
| D-168 | 2026-12-27 | T063 | From level 3 on every other order is refused, also exits. | Two orders could otherwise close the same position twice and open a new one. |
| D-169 | 2026-12-27 | T063 | Flatten cancels everything first, waits 10 seconds for late orders, then sends one limit order for each position. Each try waits 10 seconds and accepts 0.5% more, at most the 2% of `risk_limits.toml`. Options begin at 5% and stop at the owner's largest spread. The times and first steps are (my choice). | A market order could be filled at any price. |
| D-170 | 2026-12-27 | T063 | Short positions are closed first. While a sold option is open, its shares and bought options of the same underlying stay. | They may be what covers the sold option. |
| D-171 | 2026-12-27 | T063 | After 30 seconds without a sign of the trading process, or without the database, the watchdog sets level 2. It does not flatten by itself. After a start or after the computer slept, the 30 seconds begin again. | The design asks for 30 seconds. Closing everything is a decision for a person. |
| D-172 | 2026-12-27 | T063 | The way back to normal needs a connected broker, a written reason and a comparison without differences that is newer than the emergency. | From the design. |
| D-173 | 2026-12-27 | T063 | An emergency trade is divided among the strategies that held the instrument. | The ledger of each strategy has to be right afterwards. |
| D-174 | 2026-12-27 | T063 | Level 2 also cancels orders that make a position smaller, if all of them together could go past zero. | Only orders that surely protect may stay. |
| D-175 | 2026-12-27 | T063 | If the market is closed, flatten waits until it opens, and tells the person if something is still open three minutes later. | Limit orders cannot be filled while it is closed. |
| D-176 | 2026-12-27 | T063 | Limit of the program: if the broker cannot be reached while an emergency order is still working there, and a person sells the same thing by hand, both can be filled. The runbook says to cancel the open orders first. | A drill found it. Software without a connection cannot see it. |
| D-177 | 2026-12-27 | T064 | Alpaca is used with plain web requests and `websockets`, not with `alpaca-py`. Only the address `https://paper-api.alpaca.markets` is accepted; every other address, also the live one, is refused when the adapter is made. | Numbers stay exact, and there is one place that decides where an order can go. |
| D-178 | 2026-12-27 | T064 | Trades are read only from Alpaca's list of activities, also when a message says that something was traded. | The message and the list may name the same trade differently. One source means that no trade is counted twice. |
| D-179 | 2026-12-27 | T064 | Fees are 0 in the Alpaca paper account. | Alpaca says that paper accounts do not simulate fees. Real results would be lower. Backtests keep our own cost model. |
| D-180 | 2026-12-27 | T064 | If Alpaca refuses an order, we first ask whether it already has our ID. Only then the order counts as refused. | A second try with the same ID must never look like a new refusal, and never makes a second order. |
| D-181 | 2026-12-27 | T064 | An order at Alpaca is not changed. It is cancelled, and a new one is sent. | Alpaca makes a new order with another ID for each change, which could be lost. |
| D-182 | 2026-12-27 | T064 | Alpaca gets at most 90 requests a minute from each of our programs, and prices at most 100 (my choice). | Alpaca allows 200 a minute for each account, and the trader and the watchdog share them. |
| D-183 | 2026-12-27 | T064 | Live prices use the free plan by default: shares from one exchange (IEX), and option prices that Alpaca changed ("indicative"). Only option contracts of the usual form (100 shares) up to 100 days and 30% from the share price are used (my choice). | It costs nothing and is good enough for paper. It is not good enough to judge a strategy with small margins. |
| D-184 | 2026-12-27 | T064 | Options that were assigned or exercised are noticed only as a difference in the comparison with the broker. New entries stop then, and a person must look. | Alpaca sends no message about them, and shows them in paper accounts only on the next day. |
| D-185 | 2026-12-27 | T064 | If two processes handle the same order, the slower one changes nothing any more once the order was sent. | A full test run showed that it stopped with an error. No second order was sent. |
| D-186 | 2026-12-27 | T065 | Only the ports 7497 (TWS, paper) and 4002 (IB Gateway, paper) are accepted, only account numbers that begin with DU, and the connection is closed at once if the login shows any other account. | Three separate locks, so one wrong setting cannot reach a live account. |
| D-187 | 2026-12-27 | T065 | Each program has its own fixed number at IB Gateway: trader 11, watchdog 12, prices 13, history 14, the app 40 to 59. Two programs with the same number are refused. | Only the number that sent an order can cancel it, also after a restart. |
| D-188 | 2026-12-27 | T065 | Interactive Brokers takes the same order ID twice, so the adapter looks first and sends one order at a time. If it shows trades of an order but not the order, nothing is sent. | A double order is worse than a late one. |
| D-189 | 2026-12-27 | T065 | After 10 minutes without an answer (my choice) the message changes from "restarts once a day" to "may need its weekly login". After each break the records are compared before new entries. | The daily restart ends by itself. The weekly login needs a person. |
| D-190 | 2026-12-27 | T065 | The price of a position comes from their account messages, which may be three minutes old. The watchdog needs it to close a position. Every broker adapter is now tested for it. | A test showed that without it the watchdog could not sell. The limit of the watchdog gets wider with each try, so an old price delays the sale but does not stop it. |
| D-191 | 2026-12-27 | T065 | Closing everything uses their global cancel. It also cancels orders that a person made by hand in the same login. | In an emergency nothing may be left that could open a position. |
| D-192 | 2026-12-27 | T065 | Live prices come from Alpaca unless `[live_prices] source` says "ibkr". Futures only have prices with "ibkr". Delayed prices are never used as live ones. Option chains still come from Alpaca. | One source at a time is easier to check. |
| D-193 | 2026-12-27 | T065 | A new account can make only one entry before its first market close, because its value at the start of the day is saved at the close. Not changed. | It is on the safe side. It only touches the first day. |
| D-194 | 2026-12-27 | T065 | The check in `test_downloads.py` that history of Interactive Brokers is not available was replaced: it is available now, and without a login it fails with a message. | T065 brings that connection. The old check described a gap. |
| D-195 | 2026-12-27 | T066 | Limit chase, TWAP, VWAP and tranches are only used to enter a position. Exits and adjustments always use one order at the price that is shown. After an exit or adjustment, the entry adds nothing more. | An exit protects. It must never wait for a schedule. |
| D-196 | 2026-12-27 | T066 | Only one part works at a time, for at most 60 seconds (my choice). The next one waits until the trades of the last one are in the ledger. The order service checks the total again on its own. | So the total cannot pass the whole, also after a restart. |
| D-197 | 2026-12-27 | T066 | The limits for value, loss and volume of one order count for the whole entry, not for the part. All parts count as one entry of the day, but each part counts for the orders per minute. | Splitting must not be a way around a limit. |
| D-198 | 2026-12-27 | T066 | No part has a price more than 1% worse than at the start, unless the strategy sets `price_limit_pct`, at most 5% (my choices). Beyond it nothing is sent, until the time is over. What is not filled then is cancelled. | This is the price and time limit of the task. |
| D-199 | 2026-12-27 | T066 | Limit chase begins in the middle between bid and ask. A tranche follows only if the one before was filled completely. VWAP uses the usual volume of the last 30 days from your saved bars of 30 minutes or less, and does not start without at least 5 days of them. It is not offered for options. | The documents name the methods but do not describe them, so these are my definitions. |
| D-200 | 2026-12-27 | T066 | The rules run every 5 seconds, so a chase with a shorter pause still waits about 5 to 10 seconds between two orders. | The old order must have ended before the next one is sent. |
| D-201 | 2026-12-27 | T066 | The connection class for prices and history of Interactive Brokers moved from the wiring into the adapter. | The rule allows broker libraries only in adapters. The audit check found it after the T065 commit. |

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
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| argon2-cffi | 25.1.0 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| psutil | 7.2.2 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| hypothesis (tests only) | 6.179.0 | MPL-2.0 |
| mypy (tests only) | 2.5.0 | MIT |
| anyio (tests only) | 4.16.0 | MIT |
| types-psutil (tests only) | 7.2.2.20261223 | Apache-2.0 |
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
| U-007 | Open: the rate limit sees only the direct caller. Behind the cloud web server it needs the real address. | T101 |
| U-008 | UNVERIFIED: a real Telegram message and a real email. Tests use stand-ins, because both need the owner's keys. | before paper trading (T104) |
| U-009 | Open: the clock is compared only with the database, which shares the clock of the same computer. An outside time source is needed. | T101 |
| U-010 | Open: if the whole computer stops, nothing on it can send an alert. An outside monitor is needed. The web page server is not watched either. | T101 |
| U-011 | Open: backups are on the same computer as the database. Copy them elsewhere, and keep `MASTER_KEY` apart from them. | T101 |
| U-012 | UNVERIFIED: Safari accepts the secure login cookie on `http://127.0.0.1`. | T090 |
| U-013 | Open: the exchange's public list of halts can be read by our code, but nothing downloads it yet. The owner must accept the exchange's terms of use first. Until then a halt is entered by hand or comes from the broker (T064). | T064 |
| U-014 | UNVERIFIED: trading hours and holidays of futures. The exchange's website refuses automatic reading. Until they are checked, futures prices are refused. | T065 |
| U-015 | Open: the daily backup holds the database, not the price files. Downloads can be repeated, but your own files should be kept elsewhere too. | T101 |
| U-016 | UNVERIFIED: the broker replies in the tests are written in the documented format, not recorded from a real account, because that needs the owner's keys. | T064, T065 |
| U-017 | UNVERIFIED: whether Interactive Brokers counts share volume in single shares or in hundreds. Do not use its volume before this is checked. | T065 |
| U-018 | UNVERIFIED: Interactive Brokers' exchange fees for options and futures, and its options regulatory fee per exchange. Real costs are higher than shown. | T065, first paper fills |
| U-019 | UNVERIFIED: the days in a year for Interactive Brokers' margin interest (360 used), and the value on which it counts the fee for borrowed shares (market value used). | T065 |
| U-020 | UNVERIFIED: commissions and audit trail (CAT) rates before 2026-12-26, SEC rates before 2025-04-24 and TAF rates before 2025. | T070 |
| U-021 | UNVERIFIED: how Interactive Brokers rounds small fees. The total is rounded to the nearest cent. | T065 |
| U-022 | UNVERIFIED: how Alpaca answers for an order ID it does not know (404 assumed) and for an ID that is used twice (any refusal, then we ask for the order). Its pages do not say. The optional test with your paper account checks both. | T064, first paper orders |
| U-023 | UNVERIFIED: the price step of each option contract. 0.05 dollars is used for all. | first paper orders |
| U-024 | UNVERIFIED: whether Alpaca's share sizes in live quotes are shares or lots of 100. They are read as shares, which is the careful way. | first paper orders |
| U-025 | UNVERIFIED: the paper port 4002 of IB Gateway. The official pages that can be read only give the ports of TWS (7496 live, 7497 paper). The account number check protects even if this is wrong. | first paper orders with Interactive Brokers |
| U-026 | UNVERIFIED: that every paper account number begins with DU. If yours does not, it is refused, and you should tell me. | first paper orders with Interactive Brokers |
| U-027 | UNVERIFIED: that a combined option order with a price below zero means that we receive money, and that it is only filled as a whole. | first combined paper order |
| U-028 | UNVERIFIED: how long an order ID may be (40 characters used), how many days the list of ended orders goes back, and whether sizes in live quotes are lots. | first paper orders with Interactive Brokers |
| U-029 | Open: Interactive Brokers shows trades only since midnight. If the app is off for more than a day after a trade, that trade must be added by hand. The comparison shows the difference and blocks new entries. | T101 |
