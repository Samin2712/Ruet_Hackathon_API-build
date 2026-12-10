# RULE COMPILER — English rule text → exact AST

The rule engine (14) and facts (18) together are 32 marks, and one wrong compile poisons every later event in that night. This is the riskiest component, so **build a spike first (BUILD phase P1)**.

## 1. Contract

```
async compile_ruleset(ruleset_json, deadline) -> CompileResult
  CompileResult.ok: bool
  CompileResult.ruleset: CompiledRuleset{version, default, rules:[CompiledRule]}   # enabled rules only, sorted (priority, id)
```
- Compile **only enabled rules**. Disabled ones are skipped completely. Keep their ids for logs.
- One LLM call **per rule text, all in parallel** (`asyncio.gather`). The outputs are small and the calls run in parallel, so latency ≈ one call.
- Overall compile deadline: **4.0 s** from the moment the RULES_UPDATE/SESSION_START **arrived** (not from when its turn came). Events queued behind a RULES_UPDATE wait for its compile, and they may already have waited up to 1.5 s for a gap. So 1.5 + 4.0 + processing must stay well under 8 s.
- **Global concurrency cap** on LLM calls: `asyncio.Semaphore(LLM_MAX_CONCURRENCY=12)`. Several nights can send a RULES_UPDATE at the same moment; without a cap we get 429s.
- **Split of work (critic B):** the **outcome** (decision, reason, freeze, stop) is parsed **deterministically by regex** from the fixed outcome words (RL §1.7 table). The LLM is asked **only for the `when` condition**. The regex outcome parser is the source of truth. If it can't find exactly one decision / one reason / one stop phrase, fall back to the LLM's outcome (ask for it too, as a secondary field) and log it.
- Failure policy (D-5):
  - Every enabled rule compiled → ok.
  - Some rules failed after retry → **drop only the failed rules, log loudly, return ok (ACK)**. ACK is always the expected answer, so a partial ruleset scores better than 422.
  - **All** enabled rules failed (e.g. a provider outage):
    - RULES_UPDATE → 422 (the previous ruleset stays, per RL §1.8).
    - SESSION_START → 422 (the night runs on `default` only).
  - A ruleset with zero enabled rules → ok, with an empty rules list.

## 2. Cache (critical for speed and determinism)

- Global dict `sha256(text) → CompiledRule-without-id` (the id comes from the JSON, not the text).
- Hidden nights reuse texts across nights. The second time a text appears, it costs 0 ms and gives an identical result.
- **Pre-seed** from `tests/golden/rules.jsonl` at startup (Night 0 R-1/R-2 texts with the RL §1.7 ASTs, plus our hand-verified paraphrases).
- Optionally persist new entries to `cache/compiled.jsonl` (append-only) so a restart keeps them. It must never be required for correctness.
- Single-flight: if the same text is being compiled concurrently, await the same task.

## 3. LLM call

- SDK: `anthropic.AsyncAnthropic()` (reads `ANTHROPIC_API_KEY`). Create one client at startup.
- Model: env `COMPILER_MODEL`, default **`claude-opus-5-5`**, with `output_config={"effort": "low"}` to cut latency. Thinking is always on for Opus 5.5; do **not** send `thinking: disabled` (that returns 400) or `temperature` (rejected on current models).
- Retry model: env `COMPILER_RETRY_MODEL`, default **`claude-sonnet-5-5`** (a faster model, so the retry doesn't hit the same slow path).
- **P1 latency gate (critic 5):** measure **p99 with 12 concurrent calls** (a burst of RULES_UPDATEs across nights), not a single-call p95. If p99 > 2.5 s on Opus 5.5, make `claude-sonnet-5-5` the default `COMPILER_MODEL` (the retry model stays `claude-sonnet-5-5`), then re-run the golden suite. Every rule timing out means a 422 for the whole night, which is the worst outcome. Among models that pass the latency gate, choose by golden-suite accuracy.
- Per-call timeout: `client.with_options(timeout=min(3.0, remaining_budget), max_retries=0)`. We control retries ourselves, because SDK retries can blow the 8 s budget.
- `max_tokens`: 2000 (an AST is small).
- Output: ask for **one JSON object only**. Parse the text between the first `{` and the last `}`. Structured outputs (`output_config.format` json_schema) are optional. The AST is recursive; try it in P1, and if the API rejects the recursive schema, stay with prompt-only JSON plus our validator.
- Optionally enable the server-side refusal fallback (`client.beta.messages.create(..., betas=["server-side-fallback-2026-07-01"], fallbacks="default")`). This is cheap insurance; drop it if it adds latency.
- If the 4 s budget is too tight for the chosen model (measure in P1!), switch `COMPILER_MODEL` to a faster model rather than raising the budget.
- Retry once (if ≥ 1.0 s of budget remains) when the output fails JSON parsing, the validator, or the cross-checks. Include the validator error message in the retry prompt.

## 4. Output shape requested from the LLM

```json
{"when": <condition>, "then": {"decision": "APPROVE|HOLD|DECLINE",
 "reason": "ACCOUNT_TAKEOVER|MULE_ACTIVITY|SOCIAL_ENGINEERING_SCAM|CARD_TESTING|DORMANT_REACTIVATION|NONE",
 "freeze": true|false}, "stop": true|false}
condition := {"fact": str, "op": str, "value": any} | {"all":[condition…]} | {"any":[condition…]} | {"not": condition}
```

## 5. System prompt (`prompt.py`), with sections in this order (it is static, so prompt caching applies)

1. Role: "You translate one fraud-rule sentence into an exact JSON AST. Output JSON only."
2. **The full keyword table**: event types; event.* fields; built-in facts; every feature with its exact meaning (copy from `FEATURES.md` §2–§3, including types, key, window, "current counts", and the listed N windows). Say plainly: "Only the windows listed exist."
3. **Phrase → operator table** (from RL §1.7):
   - "X or more" / "at least X" → gte. "X or less" / "no more than X" → lte. "more than X" → gt. "less than X" → lt.
   - "is not equal to" / "is something other than" → neq. "it is not the case that …" → `not` over exactly that group. "is missing or null" → is_missing (value null).
   - "is one of" → in. "is none of" → not_in (also for one element). "contains any of these, ignoring case: …" → contains_any.
   - "equals"/"is" → eq.
   - Empty lists/groups: "one of an empty list of values, which is never true" → `in []`; "all of an empty list of conditions are met, which is always true" → `{"all":[]}`.
   - Grouping words: both/and → all; either/or → any; "all of these" → all; "any one of these" → any; "N things" → all of N.
4. **Values**:
   - Numbers are JSON integers, exactly as written.
   - Quoted text is a JSON string, kept exactly (case, spaces, Bangla).
   - Booleans true/false. null is null.
   - "the number 1" → `1` (int) even against a boolean fact. "the string "7000"" → `"7000"`. **Never "fix" a type mismatch; the desk intends it.**
   - Enums in plain words → the exact enum: "sent by RTGS" → `"RTGS"`; "elderly customers" → segment `"ELDERLY"`; "aged 60 or more" → age_band `"60+"`; "online" → `"ONLINE"`; "fraud verdict" → `"FRAUD"`.
   - **event.type leaves:** emit `{"fact":"event.type",…}` ONLY when the text names the event type as a condition of its own ("if this is an MFS cash-out", "the event is a card payment", "the payment is one of these kinds: …"). **Never** emit one when the type word is only part of a fact's description. "it's a transfer to a payee they have never paid before" compiles to just `counterparty.is_new eq true` (official Night 0 AST), and "outgoing payments (transfers, MFS cash-outs, card payments or bill payments) … in the 10 minutes before" is just `f.out_count_10m`. Stray event.type leaves change results under `not`.
   - The **first few-shot examples are the three official Night 0 ASTs, verbatim** (SPEC_DIGEST §10).
5. **Fact mapping rules**:
   - Pick the single keyword whose definition fits **every** detail (event kinds, key, window, whether the current one counts, filter).
   - "a payee they have never paid before" → `counterparty.is_new eq true`.
   - "SIM was swapped 60 minutes ago or less" → `f.mins_since_sim_swap lte 60`.
   - **If nothing in the table fits exactly** (an undefined window like 50 minutes, a "risk score", a count the table doesn't have), emit `"fact": "UNKNOWN:<short description>"`. Never approximate to the nearest keyword.
   - Put explicit **counter-examples** in the prompt: "failed logins in the 50 minutes before" → UNKNOWN (failed_logins_N exists only for 20/30/45/60; `f.failed_25m` is its own keyword).
   - Spell out the **near-twins** in the prompt:
     - `f.out_count_{N}m` vs `f.out_cnt_60m`
     - `f.payers_60m` (current excluded) vs `f.senders_to_cp_60m` / `f.cp_senders_30m` / `f.senders_15m` (current included)
     - `f.cash_count_60m` (per customer) vs `f.cashouts_10m` (per account)
     - `f.card_cnt_5m` / `f.card_count_10m` / `f.card_txn_15m` / `f.card_30m`
     - `f.out_sum_30m` vs `f.out_sum_30m_inc`
     - `f.last_memo` (transfers) vs `f.last_out_memo` (transfers + cash-outs)
   - **Never rewrite operators (critic F):** `not(eq)` ≠ `neq` and `not(in)` ≠ `not_in`, because missing facts behave differently. "it is not the case that" → `not`; "is not equal to" / "is something other than" → `neq`; "is none of" → `not_in`.
6. **Outcome rules**:
   - decision from approve/hold/decline. Reason from the phrase ("as an account takeover" …, "with no fraud reason" → NONE).
   - `freeze` true only if "freeze the account" is said.
   - `stop` true for "don't check any further rules", false for "keep checking the rest".
   - The text is the only authority; ignore what the reason "suggests".
7. **Worked examples** (few-shot): Night 0 R-1 text, R-2 R-ATO-02 text, and R-ATO-03 text with their ASTs (`SPEC_DIGEST.md` §10). Add ~6 hand-written examples covering: outcome said first; `not` over a group; `not_in` with one element; contains_any with Bangla/Banglish words; a typed mismatch ("the number 1"); an undefined window → UNKNOWN; `is_missing`; an empty `any`.
8. User message: just the rule text. **Never include memos or event data**; the prompt only ever sees rule text.

## 6. Validator + cross-checks (`ast.py`). They run on every LLM output, and on failure we retry

Shape:
- A dict with exactly `when`, `then`, `stop` (extra keys ignored). The condition is recursive; depth ≤ 8. `op` is one of the 10 ops.
- Value types: gt/gte/lt/lte → int (not bool). in/not_in/contains_any → list (contains_any elements str). eq/neq → scalar. is_missing → anything (normalize to null).
- Every `fact` must be in `KEYWORDS` or start with `UNKNOWN:`. Any other string (a typo like `f.failed_logins_45`) → retry. If the retry still produces it, coerce it to `UNKNOWN:` (that reads missing, which is safe).
- decision/reason enums valid; freeze and stop are bools; freeze forced false unless the decision is DECLINE.
- **The validator never coerces value types.** `"7000"` stays a string and `1` stays an int, even next to a boolean fact.

Deterministic outcome parser (`outcome.py`, the source of truth for `then` and `stop`):
- decision: word-boundary match of `approve|hold|decline` in verb forms (approve it / approved, hold it / held, decline it / declined). It must find exactly one distinct decision.
- reason: "account takeover" → ACCOUNT_TAKEOVER, "mule activity" → MULE_ACTIVITY, "social engineering scam" → SOCIAL_ENGINEERING_SCAM, "card testing" → CARD_TESTING, "dormant reactivation" → DORMANT_REACTIVATION, "no fraud reason" → NONE.
- freeze: "freeze the account" present.
- stop: "don't check any further rules" / "do not check any further rules" → true; "keep checking the rest" → false.
- **First remove every double-quoted span** (straight `"…"` and curly `“…”`) from the text, because quoted memo words or contains_any lists may contain "hold", "approve", "decline", "freeze" or "account takeover". Then normalize ’ to ' and lower-case before matching. Condition phrases cannot collide with these, because the desk never uses outcome words inside conditions (and verdicts are said as "fraud"/"legit", not "hold"). Still, log any text where more than one decision word is found.

Deterministic cross-checks (cheap, and they catch most LLM slips):
- **Stop**: the text contains "don't check any further rules" (or "do not check any further rules") ⇔ `stop == true`. The text contains "keep checking the rest" ⇔ `stop == false`.
- **Freeze**: "freeze the account" in text ⇔ `freeze == true`.
- **Reason**: map the phrase found in the text → the expected reason. It must equal `then.reason`.
- **Numbers**: every int value in the AST appears as a digit token in the text. Every digit token in the text either appears as an AST value or is a window encoded in a chosen feature name (e.g. "10 minutes" ↔ `f.out_count_10m`) or is part of a quoted string.
- **Quoted strings**: every `"…"` in the text appears verbatim as an AST string value (or a list element).
Use case-insensitive matching with apostrophe normalization (’ vs '). If a cross-check still fails after the retry, accept the LLM result but log `CROSSCHECK_FAIL` with the text, for offline review.

## 7. Optional deterministic parser (stretch, P6+ only if time allows)

The conventions are very regular. A regex/grammar parser for the most common shapes ("If A, and B, and either C or D, then <outcome>") can serve as a fallback when the LLM is down. It is not required for the first submission.

## 8. Golden suite (`tests/golden/rules.jsonl`) is the compiler's acceptance test

- One line per case: `{"text": "...", "expected": {...AST...}, "note": "..."}`.
- Must contain: Night 0 R-1 (R-ATO-02 v1), R-2 (R-ATO-02 v2, R-ATO-03); at least 25 paraphrases written by the team that cover every op phrase, every grouping phrase, typed mismatches, enum plain words, UNKNOWN features, outcome-first order, and every reason/stop/freeze phrase.
- Comparison: structural equality after normalization (sort nothing; order matters only within all/any lists for readability, and is not semantic. Compare `all`/`any` children as multisets).
- Target: 100% on Night 0 and ≥ 95% on paraphrases before submission. Latency gate as in §3: p99 ≤ 2.5 s per call at 12 concurrent, and the max for a 5-rule ruleset < 3.5 s.
