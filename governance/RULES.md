# Rules: do and don't

These rules are locked. **[A]** means the audit tool checks it. **[T]** means a test must prove it. **[R]** means a person checks it.

## Working rules

| Do | Don't |
|---|---|
| Work on one task at a time, in dependency order [A] | Start a task before the ones it needs are done [A] |
| Create only files listed in `structure.json` [A] | Add, rename or move a file or folder outside that list [A] |
| Raise a change request when the plan is wrong [R] | Edit locked files, run `audit.py lock`, or work around a blocked edit [A] |
| Save real test output as evidence [A] | Mark a task done without evidence, or write evidence by hand [A, R] |
| Fix the code when a test fails [R] | Skip, delete or weaken a test to make it pass [A, R] |
| Record guesses and unverified facts in `docs/DECISIONS.md` [R] | Present a guess as a fact [R] |

## Structure and code rules

| Do | Don't |
|---|---|
| Import only what "May use" allows [A] | Create circles between modules [A] |
| Reach another module through its `service.py` or `ports.py` [R] | Read another module's database tables [R] |
| Keep broker libraries inside adapters and data providers [A] | Mention a broker's name in strategy, risk or sizing code [R] |
| Choose adapters only in `apps/wiring.py` [R] | Create connections inside business code [R] |
| Use `Decimal` for money, prices and quantities in orders and the ledger [T] | Use float for money. Research arrays may use float [T] |
| Store times in UTC and read them from `core/clock.py` [A] | Call `datetime.now()` or `time.time()` directly [A] |
| Raise a named error from the error list [T] | Use a bare `except` or an empty handler [A] |
| Give each class one job and keep functions short [R] | Build one large class that does everything [R] |

## Trading rules

| Do | Don't |
|---|---|
| Send every order through risk, then the router [T] | Call a broker's submit anywhere except `orders/router.py` [T]. The emergency process may only cancel or reduce |
| Give each order a unique client order ID before sending it [T] | Send again after a timeout without first asking the broker [T] |
| Refuse new entries when data is old, a check fails or records disagree [T] | Guess a missing price, position or limit [T] |
| Use limit orders by default [T] | Send a market order unless your settings allow it [T] |
| Use paper accounts for all development [T] | Connect to a live account before T105. The builder never does this [T, R] |
| Block options and futures until `eligibility` is confirmed [T] | Treat a broker's technical access as legal permission [R] |
| Show paper and live differently on every screen [T] | Turn on live trading through a setting on the screen alone [T] |

## Research rules

| Do | Don't |
|---|---|
| Act on a signal at the next bar or later [T] | Fill at the same price that created the signal [T] |
| Record when each fact became known [T] | Use revised or later information [T] |
| Count every trial, including failed ones [T] | Report only the best setting [T] |
| Show costs, trades and trial count beside every result [T] | Show a return without them [T] |
| Run the final test once [T] | Tune after seeing the final test [T] |
| Say "no edge" plainly [R] | Promise or suggest profit [R] |
| Let models give signals only [T] | Let a model, a scanner or n8n place an order [T] |

## Security rules

| Do | Don't |
|---|---|
| Encrypt broker secrets, and keep the key outside the database [T] | Put a secret in code, logs, tests, the browser or a chat [T] |
| Check permission on the server for every route [T] | Rely on hiding a button [T] |
| Run user formulas and indicators in a limited process [T] | Use `eval` or `exec` [A] |
| Ask for multi-factor login for live trading, limits and broker changes [T] | Use broker keys that can withdraw money, when the broker offers a choice [R] |
