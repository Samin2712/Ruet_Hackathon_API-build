# AGENTS.md — instructions for coding agents (Codex, Claude Code)

Project: **Night Watch**, RUET CSE Fest 2K27 Byte City Mission 01. A real-time fraud rule engine API (`GET /health`, `POST /decide`).

## Start here
Read `docs/mission1/HANDOFF.md` first. It gives the build order, the non-negotiables and the decisions log, and links the other docs:
`SPEC_DIGEST.md` → `ARCHITECTURE.md` → `FEATURES.md` → `RULE_COMPILER.md` → `TEST_PLAN.md` → `DEPLOY.md`.
The source of truth is the PDFs in `problem_set/` plus `problem_set/Night_Watch_Night_0.json`.

## Working rules
- Python 3.11+, FastAPI, uvicorn **with exactly 1 worker**. State is in memory. Do not add a database or a second process.
- No Pydantic request-body models on `/decide`. Parse the raw body yourself. Never emit a framework 422 or a 500.
- Python `bool` is a subclass of `int`. Use the `strict_eq` / `jtype` helpers for every comparison of event or fact values.
- The LLM (Anthropic SDK, `AsyncAnthropic`) is used only to compile rule *conditions*. Never use it for decisions. Never send memo or event data to it.
- Never add fraud logic of your own. Enforce the rule text exactly.
- Make small, frequent commits with clear messages (a contest rule: the repo must show steady work). Never commit `.env` or API keys.
- After every phase, run `pytest -q` and `python tools/replay.py --base-url http://127.0.0.1:8000 problem_set/Night_Watch_Night_0.json tests/scenarios/*.json`.
- Expected answers in `tests/scenarios/` are written **by hand from the spec**. Never generate them by running our own service.
- If the spec is ambiguous: choose the reading most consistent with the PDFs, log it in the decisions table in `docs/mission1/HANDOFF.md`, and continue.
- Code freeze is at 21:30 BST on 10 Dec. After the final deploy, do not redeploy or change the deployed branch until 14 Dec 22:00.
