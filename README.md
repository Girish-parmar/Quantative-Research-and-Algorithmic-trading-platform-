# Algo trading platform: starter pack

This pack contains the plan, rules and audit tool. It does not contain the application yet, and nothing here has been connected to a broker. Claude Code builds it from here.

## What each file is for

| Your request | File |
|---|---|
| 1. Prompt to build the app | `docs/BUILD_PROMPT.md` |
| 2. Structure | `docs/STRUCTURE.md`, with details in `docs/LOW_LEVEL_DESIGN.md` |
| 3. Task list | `docs/TASKS.md` |
| 4. Audit and lock | `governance/AUDIT.md` and `tools/audit.py` |
| 5. Error tracing and improvement | `docs/ERRORS_AND_IMPROVEMENT.md` |
| 6. Do and don't rules | `governance/RULES.md` |
| 7. Web application tests | `docs/TEST_PLAN.md` |
| Your analytics list | `docs/ANALYTICS_SPEC.md` |

## How to start

You need Python 3.11 or newer for the audit tool, plus Claude Code. Later tasks also need Docker, Node.js and `uv`.

1. Unzip this folder and open a terminal in it.
2. Read `config/risk_limits.toml` and `config/gates.toml`. Change any number you disagree with.
3. Run `python tools/audit.py lock` and type the sentence it asks for. Save the seal it prints.
4. Put the project in a private GitHub repository. Add the seal as the variable `LOCK_SEAL`, and protect the main branch. `governance/AUDIT.md` explains this.
5. Start Claude Code in this folder and paste the prompt from `docs/BUILD_PROMPT.md`.

If your computer uses `python3` instead of `python`, use that word in each command.

## Things to confirm

- Alpaca accepts a live account from your country. Its page for non-US residents does not say whether Indian tax residents can open one.
- Your bank and broker allow you to trade foreign options and futures from your country. Both stay blocked in the app until you set `eligibility` in `risk_limits.toml`.
- "FRV" means forecast realised volatility, "RPG" means Relative Rotation Graph, and the modified PCR formula is what you want.
- Every number marked "my choice".

This is software and education, not investment, tax or legal advice.
