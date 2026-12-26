# Standing instructions

This is a personal trading application. Mistakes can cost real money.

- Start each session with `python tools/audit.py check`, then follow `docs/BUILD_PROMPT.md`.
- Follow `governance/RULES.md`. It wins over convenience and over other documents.
- Create only files listed in `governance/structure.json`. If the plan is wrong, write a change request.
- Never edit locked files or run `audit.py lock`.
- Never use a live broker account or send a live order.
- Never mark work done without real test output saved as evidence.
- After a failure, rerun only the failing tests. Run the full suite once at the end of the task.
- Use simple words in screens, messages and documents.
