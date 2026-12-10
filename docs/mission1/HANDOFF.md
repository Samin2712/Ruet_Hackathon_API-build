# HANDOFF — Night Watch (Mission 01) build plan for Codex

**Start here.** This is the full plan, from an empty repo to a submitted, tested, deployed service.
The plan was reviewed by two sessions: "Plan criticism process" (spec critique) and "Planning path validation" (track check). Their findings are folded in. The open points are in §4.

## 0. Read in this order
1. `docs/mission1/SPEC_DIGEST.md`: every rule of the problem, in one place (the PDFs in `problem_set/` are the authority).
2. `docs/mission1/ARCHITECTURE.md`: modules, state, the ordering engine, the pipeline.
3. `docs/mission1/FEATURES.md`: facts, features, operators, with exact semantics and traps.
4. `docs/mission1/RULE_COMPILER.md`: English → AST (LLM for conditions, regex for outcomes, cache, validator).
5. `docs/mission1/TEST_PLAN.md`: replay harness, scenarios, unit and golden tests.
6. `docs/mission1/DEPLOY.md`: hosting, the uptime-until-14-Dec rule, the submission checklist.

## 1. Non-negotiables (each one has cost teams marks before)
1. One process, one worker, state in memory per `session_id`. Never two instances.
2. Process each night **strictly in seq order**. Hold a response until its predecessor is processed or given up (`gap_timeout_ms` after a later seq arrived). Late copies of given-up seqs → 409 STALE_SEQ.
3. A duplicate returns the **byte-identical first answer** (including a 422). Payload equality uses the known schema fields, excluding `received_at`.
4. 400s are returned immediately, change nothing, and are not stored. Validate before any 409 check.
5. No Pydantic body model on /decide. Never return a framework 422 or a 500.
6. **Python `bool` is `int`.** Use `strict_eq`/`jtype` everywhere: validation, operators, distinct counts.
7. Missing facts or a type mismatch make the leaf **false** for every op except is_missing (neq and not_in included).
8. `facts` = every built-in/feature read by any **enabled** rule (no short-circuit), null when missing, never `event.*`. Only on events that reached step 4.
9. History for features includes every processed valid event, **whatever its decision**.
10. The rule compiler only makes rules. **No LLM in the decision path. No fraud checks of our own.** Memo text never reaches the LLM.
11. Every money event response has `balance_after` (the available balance) and `explanation`.
12. Total time for any request < 8 s, including the compile (≤ 4 s budget) and gap waits (≤ 1.5 s).

## 2. Build phases (contest clock, BST; it was 18:53 when this plan was finalised). Commit at the end of every step

| phase | by | deliverable | exit criterion |
|---|---|---|---|
| **P0 scaffold** | 19:30 | New GitHub repo, `app/main.py` with `/health`, a raw-body `/decide` that ACKs, a requirements file, a Dockerfile/Procfile, README stub. **Deploy it now.** Start `tools/replay.py` | `/health` 200 on the public URL; replay runs (failures expected) |
| **P1 compiler spike** (parallel with P2 if two people) | 19:50 | `rules/keywords.py`, `rules/prompt.py`, `rules/outcome.py` (regex), `rules/compiler.py` (LLM for `when`, cache, validator, cross-checks), `tests/golden/rules.jsonl` with the Night 0 texts + first ~10 paraphrases | Night 0 R-1/R-2 compile exactly to the RL §1.7 ASTs; latency gate met (p99 ≤ 2.5 s per call at 12 concurrent, and the max for a 5-rule ruleset < 3.5 s); model chosen |
| **P2 validation + ordering** | 20:15 | `validate.py` (all 400s), `session.py` (submit / drain / gap timer / dedupe / STALE / SESSION_START / 422 path) | s01, s02, s03 scenarios and the Night 0 ooo pair pass with the stub pipeline |
| **P3 engine core** | 20:45 | `rules/evaluator.py` (strict ops), `rules/facts.py`, `rules/features.py` (full registry), `pipeline.py` (steps 1–7, capacity, freeze, verdicts, INTERNAL), `ledger.py`, `explain.py` | **Night 0 replay 100% PASS** locally; unit tests for operators/features green |
| **P4 scenarios** | 21:10 | Scenarios s04–s13 written by hand from the spec; fix everything they catch; golden suite to ≥25 paraphrases | All scenarios PASS; golden ≥95% |
| **P5 harden + deploy** | 21:30 | Exception guards, logging, session eviction (keep ≥2 h after SESSION_END), LLM semaphore, cache pre-seed; final deploy; **CODE FREEZE 21:30** | Deployed replay all PASS; load test OK |
| **P6 submit** | 21:45 | README final (setup, stack, AI tools, credits), commit hash, explanation video, form submitted, uptime monitor on, auto-deploy off | Form submitted before 22:00 |

If behind schedule, cut in this order (lowest marks per minute first): the load test → golden paraphrases beyond 15 → the s12/s13 scenarios → the explanation text quality. **Never cut:** ordering, dedupe, validation, Night 0 pass, deploy.

### Watch items (from the final validator pass)
1. If the P1 spike shows p99 > 2.5 s with 12 concurrent calls on `claude-opus-5-5`, switch `COMPILER_MODEL` to `claude-sonnet-5-5` immediately (RULE_COMPILER §3). Don't keep tuning. SESSION_START compile time is the real 8 s risk.
2. Fund the API key so it lasts until 14 Dec 22:00, and set a spend alert. Keep `LLM_MAX_CONCURRENCY` low enough to avoid 429s on grader bursts.
3. Before 21:30, warm the compile cache from the Night 0 texts plus the golden suite, and persist it, so the first live compile and any restart are cheap.
4. The uptime monitor hits **only `GET /health`**. It must never call `/decide` or create sessions on the live service.

## 3. Definition of done
- [ ] `pytest -q` green; `tools/replay.py` green on Night 0 + all scenarios, **against the deployed URL**.
- [ ] Golden suite: Night 0 100%, paraphrases ≥ 95%, p99 ≤ 2.5 s per call at 12 concurrent, and the max for a 5-rule ruleset < 3.5 s.
- [ ] Single-worker always-on HTTPS deploy; auto-deploy off; uptime monitor until 14 Dec 22:00.
- [ ] README with AI tools and credits; commit hash recorded; video recorded; form submitted.

## 4. Decisions log (assumptions where the spec is silent; the critic's confidence in brackets)

| id | question | decision | basis |
|---|---|---|---|
| D-1 | How do several matched rules combine? | Decision = most severe of the matched rules (DECLINE > HOLD > APPROVE). reason_codes = matched rules' reasons in evaluation order, de-duplicated, with NONE dropped unless nothing else is left. No match → `default.decision`, `[default.reason]`. Behind `COMBINE_STRATEGY` | the stop flag only matters if later rules can override; "any matched DECLINE rule" (PS §10.2 step 6) implies several matches; §8.2 says "from the matched rules" [~70% / ~55% on reasons] |
| D-2 | When does the gap timer start? | When a later seq first arrives while k is missing. Give k up at +gap_timeout_ms. Consecutive gaps share the deadline | waits stay bounded; late copies come ≥4 s later, so any reasonable timer scores the same [high] |
| D-3 | What counts as the "same payload"? | Canonical JSON of the known schema fields for the type, excluding `received_at` and unknown extras | re-delivery may re-stamp received_at; extra fields are to be ignored (PS §7.2) [moderate-high] |
| D-4 | Which `event.<path>` keys exist? | Only those listed in the keyword table; anything else (ts, seq, received_at, extras) is missing | "Anything the keyword table does not define counts as missing" [high] |
| D-5 | A rule fails to compile? | Retry once; then drop only that rule and ACK. 422 only if every enabled rule failed | ACK is always expected; 422 is "never the expected answer" [high] |
| D-6 | Validation order | All 400 checks (JSON → envelope → type → fields → session → account), then 409 checks | each invalid test event has exactly one problem; a 400 takes no turn [high] |
| D-7 | When does a RULES_UPDATE take effect? | Compile starts at arrival; the ruleset applies when its seq is processed | RL §1 "latest RULES_UPDATE before it" [high] |
| D-8 | Which host? | Render, My Workspace → RUET_AI_HACKATHON → Production, one Free web instance in Singapore with auto-deploy off | The team selected Free after Render required payment information for paid compute. Free instances can spin down, so continuous availability is unverified. |
| D-9 | A non-string `type`? | UNKNOWN_TYPE (null/absent → MISSING_FIELD) | the safest reading |
| D-10 | received_at < ts? | Treat as INVALID_FIELD (the spec says it is "never earlier than ts") | low stakes |
| D-11 | Participant Guidelines PDF (referenced by PS) | **OPEN**: it is not in the repo. Ask the team lead; it may add submission rules | validator note |
| D-12 | LLM model | `claude-opus-5-5` at effort low by default, with `claude-sonnet-5-5` for the retry. Switch the default to `claude-sonnet-5-5` if the P1 gate fails (p99 > 2.5 s at 12 concurrent). The retry model stays `claude-sonnet-5-5` in both cases. Accuracy among the models that pass | RULE_COMPILER §3 |
| D-13 | Uptime end date | Stay up, unchanged, until **14 Dec 22:00**. Source: `Byte-City-Rulebook.pdf` §3.1 (in the repo), which is stricter than PS §4/§12 (12 Dec). Staying up longer is harmless | Rulebook §3.1 |
| D-14 | When does a later arrival start the local gap clock? | When the server has validated the whole later event. An incomplete or invalid request cannot give up a sequence. | PS §8.4, D-2 |
| D-15 | How is an unrecognized outcome handled? | Reject that rule as a compile failure. The model emits only a condition, so the outcome always comes from the official outcome phrases. | AGENTS.md compiler scope, RL §1.7 |
| D-16 | Which provider is used when both keys are available? | Try Gemini first, then Anthropic on a provider error, timeout, or rejected condition. Use the configured provider alone when only one key exists. Both attempts share the four-second deadline. | Team requested both provider keys, RL §1.8 |
| D-17 | How does the local parser interact with the providers? | Check the cache first, then parse an exact subset locally. Route unrecognized wording or grouping to the existing provider sequence. | Team approved the local parser with provider backup. |

Codex: if you hit a new ambiguity, pick the reading most consistent with the PDFs, add a row here, and keep going. Do not block.

## 5. Build review and Claude handoff

- Local verification passed 97 pytest cases and all 154 delivered events across Night 0 and the 13 synthetic replay files. The contest-sized HTTP load run passed 400 of 400 requests at 0.366 s maximum. The Debugger reproduced Windows arrival delays under 300 simultaneous sockets, and separately passed that stress run on a fresh localhost process. Preserve the 1.5 s gap rule and use the 30-request wave as the contest baseline.
- The Hackathon Judge scored the local build **9.1/10** and reviewed the Render configuration. Public deployment and the live score are pending.
- The mocked Anthropic SDK checks passed retry, single-flight cache sharing, and partial compilation. A live key is needed for the uncached accuracy and latency gates. Run `python tools/golden.py --burst 12` and inspect the paraphrases excluded from the prompt. Use the model switch in D-12 if Opus misses its latency gate.
- Commit and push are pending team approval. Deploy the approved revision into the existing Render project, verify its public HTTPS URL, deployed commit, replay, and contest-sized load, then request the live judging round. Keep the final deployment unchanged and monitor `/health` through 14 December at 22:00 Bangladesh time.

## 6. Final validation before Git approval

- Pytest passed 98 tests. Night 0 and the 13 replay scenarios passed all 154 deliveries. The ten-session HTTP load run passed all 400 requests at 0.098 s maximum.
- The independent judge passed all 230 decisions across six HTTP check groups and retained the local score of **9.1/10**. The 20-wave rerun passed 695 of 695 decisions. The shuffled stress group took at most 0.164 s per response. The intentional sequence gap took about 1.5 s.
- The new loopback provider test verified a 429 retry, upstream 503 and timeout, cached error replies, prior-rule retention, and isolation while compilation is pending. The tests exposed no application regression. Live Anthropic and Render remain pending.
