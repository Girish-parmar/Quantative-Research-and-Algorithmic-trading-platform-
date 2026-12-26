# Audit and lock

The structure, tasks, rules, risk limits and pass marks are fixed once you approve them. The builder may propose a change, but only you can approve it.

## How the lock works

1. **Fingerprints.** `python tools/audit.py lock` records a SHA-256 fingerprint of every locked file. It works only in a terminal and asks you to type a sentence.
2. **Seal.** The command prints a 16-character seal. Save it as the `LOCK_SEAL` variable in your GitHub repository, under Settings, Secrets and variables, Actions, Variables. Keep a second copy yourself.
3. **Checks.** Every change runs `audit.py check --seal`. If the builder edits a locked file and locks it again, the seal no longer matches and the check fails.
4. **Blocked edits.** `.claude/settings.json` stops Claude Code's normal editing tools from changing locked files.

**Know the limit.** No file inside a project can fully protect itself. Blocked edits can be bypassed by a script, and someone who can change the GitHub workflow can remove the check. The protection is real only when:

- the seal is stored where the builder cannot change it,
- the main branch is protected and needs both the `audit` check and your review,
- the builder does not have administrator access to the repository.

If you do not use GitHub, run `python tools/audit.py check --seal YOUR_SEAL` yourself after each session, using your own untouched copy of `audit.py`.

## What the audit checks

| Code | Meaning |
|---|---|
| LOCK | A locked file changed after approval, or there is no approval |
| SEAL | The files do not match the seal you kept |
| STRUCTURE | A file is not in the approved structure |
| MISSING | A finished task did not create its files or unit tests |
| TASK | A task is out of order, unknown or has a wrong status |
| EVIDENCE | A finished task has no saved test output |
| BOUNDARY | A module uses something it may not use |
| ERRORS | Code hides an error |
| SECURITY | Code uses `eval` or `exec` |
| CLOCK | Code reads the time directly |
| TESTS | A unit test is skipped |
| SYNTAX | A file cannot be read as Python |

The audit does not judge whether code or evidence is good. The tests and your review do that. The boundary check covers Python only.

## Four audit points

| When | Who | What |
|---|---|---|
| Start of each session | Builder | `audit.py check`, then read the open errors |
| End of each task | Builder, then CI | All tests, `audit.py check`, evidence saved |
| End of each phase | You | Review the phase report and open change requests |
| Before live trading (T105) | You | Everything in the release list of the test plan |

A phase report has five parts: tasks finished, real test results, open errors, guesses still unconfirmed, and what you must decide.

## Verdicts

- **PASS:** every automatic check passes and nothing important is open.
- **PASS WITH NOTES:** checks pass, and each small open point has a task.
- **FAIL:** any check fails. No later task may start.

A failed trading, security or data check can never be "PASS WITH NOTES".

## Changing the plan

1. The builder stops the affected task and writes `change_requests/CR-001.md`, using the next free number.
2. It gives the reason, the exact files and tasks affected, two options, the risk, and the tests that must change.
3. The builder may continue with tasks that do not depend on the answer.
4. You approve or refuse it in the file. If you approve, you make the change or ask for it to be made on a separate branch.
5. You review the difference, run `audit.py lock` again and store the new seal.

Changing your own risk limits or pass marks also needs a new lock. That is deliberate.
