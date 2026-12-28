# Error log

Use the layout in `docs/ERRORS_AND_IMPROVEMENT.md`, section 5.
Errors that a test caught before a task was finished are not listed. These were found later, in finished work.

## E-001: a place in the past year was read on two scales
Found: 2026-12-27, comparing the finished screens with the plan      Severity: High
What happened: The strategy page said "0 to 100", but the server counts from 0 to 1. A rule "below 20" was always true. The page Analytics showed 94% as "1%".
Cause: The hint on the screen was written from memory and not from the answer of the server.
Why tests missed it: The browser tests checked that a number is shown, not that it is the right one.
Fix: One scale, 0 to 1, on every page. Analytics writes it as percent (D-305).            Test added: `building.spec.ts` "a place in the past year goes from 0 to 1", `analysis.spec.ts` "today's place in the past year"
Other places checked: every hint of a measure, and every call of `percent` in the screens.
Status: fixed

## E-002: no new strategy could be saved on a page with other prices
Found: 2026-12-27, running the whole journey in real containers      Severity: Medium
What happened: The server refused every new strategy, because the page sent a field that the document does not know.
Cause: A helper returned one more field than before, and the page copied all of them into the document.
Why tests missed it: The change and the page were in the same task, and the journey was run after it.
Fix: A new document takes only the source and the kind of the prices.            Test added: `system.spec.ts` "the example strategy is filled in and has no mistake"
Other places checked: every other use of this helper.
Status: fixed

## E-003: a rule about relative strength asked for an ID that nobody can find
Found: 2026-12-27, comparing the finished screens with the plan      Severity: Medium
What happened: The benchmark had to be typed as an internal ID. No screen shows these IDs.
Cause: The field of the server was shown as it is.
Why tests missed it: The test knew the ID.
Fix: The field takes a symbol.            Test added: `building.spec.ts` "an unknown benchmark is named"
Other places checked: every field of the screens. No other one asks for an ID.
Status: fixed

## E-004: the open profit did not follow the prices
Found: 2026-12-27, by the new test "500 instruments that change once a second"      Severity: High
What happened: The dashboard and the page Portfolio showed the open profit from the last trade or the last opening of the page. A person could see an old profit under the sign "Connected".
Cause: The page loaded these numbers again when the topic "portfolio" changed, but not when "prices" changed.
Why tests missed it: The older tests changed the ledger, never only the price.
Fix: An answer can name other topics that change it. These load it again at most every 3 seconds.            Test added: `speed.spec.ts` "500 instruments that change once a second do not freeze the page"
Other places checked: every place that shows a value, equity or profit. The profit of each strategy on both pages had the same mistake and was fixed too. Risk loads its limits every 15 seconds by itself.
Status: fixed

## E-005: 500 holdings took a second to value
Found: 2026-12-27, by the same test      Severity: Medium
What happened: Each reading of the account took about 950 ms. The page also asked for 500 names that it never showed.
Cause: One question to the database for each holding, and one request of the page for each holding.
Why tests missed it: No test had more than a few holdings.
Fix: One question for all names, now 40 to 70 ms. The page asks only for the names it shows.            Test added: `test_portfolio.py` "the value of many holdings needs one question for their names"
Other places checked: every place that reads instruments one by one. The others read the one or few that an order or a trade has.
Status: fixed

## E-006: after a new login on the same page, nothing was loaded again
Found: 2026-12-27, reading the code for E-004      Severity: High
What happened: If a session ended at the moment when a change was waiting, the next login on the same page showed "Connected", but no number ever changed until the page was opened again.
Cause: The waiting timer was stopped but still counted as running, so no new one was started.
Why tests missed it: The test of an ended session stopped at the sign-in page.
Fix: Stopping also forgets the timers and what was waiting.            Test added: `shell.spec.ts` "after an ended session and a new login, changes are loaded again"
Other places checked: all other timers of the screens.
Status: fixed

## E-007: the keyboard position was not visible on a part of the date fields
Found: 2026-12-27, by the new test of the keyboard on every screen      Severity: Low
What happened: On the calendar button inside a date or time field, the frame around the field disappeared.
Cause: The browser counts this button as a part of the field, not as the field itself.
Why tests missed it: The access rules that a program checks do not cover it.
Fix: The frame stays while any part of the field is used.            Test added: `speed.spec.ts` "every button, link and field of every screen is reached with the keyboard"
Other places checked: every screen, by the same test.
Status: fixed

## E-008: while changes never stopped, no newer number arrived
Found: 2026-12-27, by a failure in Firefox while another test saved 500 trades      Severity: High
What happened: During a constant flow of changes, such as many trades in a fast market, the pages kept their old numbers until it was quiet again. A button that waited for them stayed busy.
Cause: Each change threw away the answer that was still on its way and asked again, faster than the server could answer.
Why tests missed it: They sent one change and waited.
Fix: A change waits until the running answer has arrived, at most 10 seconds. Then it asks once.            Test added: `shell.spec.ts` "changes that never stop do not keep the answers away"
Other places checked: the reloads that follow the prices already kept a running answer. Opening an account now waits only for the list of accounts.
Status: fixed

## E-009: in the evening in New York, new tests were refused
Found: 2026-12-28, by 8 failures in the full run, which passed midnight UTC      Severity: High
What happened: From 19:00 or 20:00 in New York until midnight, the usual last day on the page Tests was one day too late. The server refused every new test, search, check and learning run until the day was changed by hand.
Cause: The pages worked out "today" in UTC, where it was already tomorrow. The server counts days at the stock market, which is right.
Why tests missed it: All earlier runs happened at hours when both days are the same.
Fix: One function gives the day at the stock market, and all pages use it: tests, models, plans, downloads, events and market hours.            Test added: `research.spec.ts` "a day on the screen is the day of the stock market, not tomorrow"
Other places checked: every place in the pages that makes a day out of the time. The server uses New York everywhere.
Status: fixed

## E-010: some texts and unknown accounts broke a request
Found: 2026-12-28, by the new test that sends hostile text into every input      Severity: Medium
What happened: 96 of 7,119 bad requests were answered with "Something went wrong inside the application" instead of a clear message. Nothing was changed or shown by them. Four causes: a text with the zero character; an account that does not exist in the emergency buttons and the emergency contact; a very long name of a time zone or a very long line in a price file; a size without an end (Infinity) in a strategy.
Cause: PostgreSQL cannot store the zero character, and nobody had thought of the other three.
Why tests missed it: Each route was tested with the mistakes that people make, not with every bad text in every field.
Fix: The zero character is refused at the door for all routes. The other three have clear messages.            Test added: `test_hostile_input.py`, and one in `test_api.py`, `test_emergency.py`, `test_providers.py` and `test_strategies.py`
Other places checked: every input of every route, with 7,602 requests.
Status: fixed

## E-011: an error message repeated a name that the caller made up
Found: 2026-12-28, by the new search for planted secrets      Severity: Low
What happened: Somebody who put a broker key in the place of a field name got it back in the message. Only this person saw it. It was not in the log.
Cause: The message names each wrong field as it was sent.
Why tests missed it: They put secrets only into the values.
Fix: Only names that look like our own fields are repeated.            Test added: `test_planted_secrets.py`
Other places checked: log, database, Redis, files and answers for 11 kinds of secrets; browser storage, built pages and the logs of all containers.
Status: fixed

## E-012: the containers held programs with known faults
Found: 2026-12-28, by the first scan of the containers      Severity: High
What happened: The scan named 73 high findings in the container of the app and 22 in the web server.
Cause: The base images bring tools that the app never uses, and the newest Caddy was built with an older Go.
Why tests missed it: This scan is a part of the security review and had not been run before.
Fix: The tools were removed and Caddy is built with a repaired Go. 22 and 1 are left, without a repaired version. Each was looked at and cannot be used here: `docs/runbooks/security.md`.            Test added: none. The scan is in the runbook.
Other places checked: the images of PostgreSQL and Redis, all Python and JavaScript libraries.
Status: fixed

## E-013: an option assignment is not found automatically
Found: 2026-12-28, by the drill-test design for F11      Severity: Medium
What happened: The comparison between the app and the broker shows a position difference after an overnight assignment, but it does not record the assignment automatically.
Cause: `settle_option` and `record_split` in the portfolio service have no caller from the reconciliation path. They must be called through the app or by a future automatic detection.
Why tests missed it: The ledger functions are correct (tests pass), but the path from "broker shows new shares" to "ledger records assignment" is not wired.
Fix: Documented in `docs/runbooks/drills.md` (F11). The difference pauses entries, so no wrong trade can follow. The person records a correction through the app. A future version should detect assignments from the broker's position events (UNVERIFIED for Alpaca, not documented for Interactive Brokers).
Other places checked: `record_split` has the same gap.
Status: open (design gap, not a code bug)

## E-014: a stock split is not found automatically
Found: 2026-12-28, by the drill-test design for F14      Severity: Medium
What happened: After a split, the comparison shows two differences (old instrument gone, new instrument appeared). Entries pause.
Cause: Same as E-013: the split function exists but is not called from reconciliation.
Fix: Documented in `docs/runbooks/drills.md` (F14). The person records the split through the app. UNVERIFIED: Alpaca prices may not be split-adjusted.
Status: open (design gap)
