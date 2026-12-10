# ARCHITECTURE — Night Watch service

## 0. Stack (decided)

- **Python 3.11+, FastAPI, uvicorn, exactly ONE worker process.** All state lives in memory, per `session_id`, with no database.
  - Never run more than one worker or replica: a second process cannot see the first one's state.
- `anthropic` SDK (`AsyncAnthropic`) is used for the rule compiler only (`RULE_COMPILER.md`). **No LLM call ever makes a decision.**
- `orjson` is optional. Use stdlib `json` with `parse_int=int` (the default) and keep big ints as Python int.
- Every handler is `async`. Do not block the event loop. There is no CPU-heavy work.

## 1. Module layout

```
app/
  main.py            FastAPI app, GET /health, POST /decide, catch-all error guard
  validate.py        request validation -> (event | ErrorResponse)
  session.py         SessionStore, SessionState, ordering/dedupe/gap engine
  ledger.py          Account, holds, credit/debit/reserve/release/capture, freeze
  pipeline.py        money pipeline steps 1-7, verdicts, non-money ACK
  rules/
    ast.py           compiled rule dataclasses + AST JSON validator
    evaluator.py     condition evaluation + operators (strict types)
    facts.py         built-in facts + event.* lookup + fact collection
    features.py      FEATURE_REGISTRY + compute_feature()
    keywords.py      KEYWORDS set (every valid fact name) + parametrised feature windows
    compiler.py      compile_ruleset(): cache -> LLM -> validate (-> optional fallback parser)
    prompt.py        system prompt text for the LLM (keyword table + conventions + examples)
  timeutil.py        parse ts (strict regex), Dhaka hour/date, whole-minute diffs
  explain.py         explanation string builder
tests/
  unit/ …            operators, features, ledger, pipeline, ordering
  golden/rules.jsonl English text -> expected AST (Night 0 + hand-written paraphrases)
  scenarios/*.json   synthetic nights in the Night_0.json delivery format
tools/
  replay.py          replays a Night_0-format file against BASE_URL, honouring waves, diffs graded fields
  gen_scenarios.py   (optional) builds synthetic nights
```

## 2. Request flow (POST /decide)

```
raw body
 └─ validate (sync, no awaits)                → 400 now if invalid (NOT stored, NOT taking a turn)
     └─ session lookup                         → 400 UNKNOWN_SESSION (except SESSION_START)
         └─ UNKNOWN_ACCOUNT check              → 400
             └─ session.submit(event)          → dedupe / mismatch / stale (409) or a future
                 └─ await future (≤ ~7.5 s safety) → (status, body) → JSONResponse
```

**Never declare a Pydantic body model on /decide (critic C).** FastAPI would answer bad input with its own 422, which the grader fails on every check. Read `await request.body()` and run `json.loads` ourselves; bad UTF-8, non-JSON, or a non-object top level → `400 MALFORMED_JSON`. Register exception handlers for `RequestValidationError` and `Exception`, so the service **never emits 500 or a framework 422**. The only 422 we ever send is `COMPILATION_FAILED`.

**One `strict_eq(a, b)` helper** (`jtype(a) == jtype(b) and a == b`) is used everywhere equality matters: validation enums, eq/neq/in/not_in, distinct-feature keys (`(jtype(v), v)`). In Python `True == 1`, `1 in [True]` and `hash(True) == hash(1)` are all true, so raw `==`, `in` and `set()` are banned on fact values.

### 2.1 Validation order (each invalid test event has exactly one problem, so the order only matters at the boundaries)

1. Body is not JSON, or not a JSON **object** → `MALFORMED_JSON`.
2. Envelope: `type` missing/null → MISSING_FIELD; `type` not a string or not a known type → `UNKNOWN_TYPE` (a non-string type: treat as UNKNOWN_TYPE, see DECISIONS D-9).
   `session_id` (str), `seq` (int, not bool, ≥1), `ts`, `received_at` (strict timestamp regex `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` that also parses as a real date) → MISSING_FIELD / INVALID_FIELD.
3. Type-specific required fields, recursively (customer block, counterparty, merchant, beneficiary, config, rules) → MISSING_FIELD if absent or null (except `memo`), INVALID_FIELD on a wrong type or impossible value:
   - ints: `isinstance(x, int) and not isinstance(x, bool)`. **Python bool is an int subclass, so guard it everywhere.**
   - `amount` > 0. `account_age_days`, `last_active_days`, `avg_monthly_out` ≥ 0 ints.
   - enums: rail, entry_mode, verdict, segment, age_band. `success` must be a bool.
   - `counterparty.first_seen`: the key must exist (absent → MISSING_FIELD); value null or a valid `YYYY-MM-DD`.
   - `memo`: absent/null OK; if present it must be a string.
   - strings: must be `str` (empty string allowed, since `""` counts as present).
   - config: `accounts` is a list of `{account_id:str, customer_id:str, balance:int}`; `hold_capacity_per_hour` and `gap_timeout_ms` are ints ≥ 0; `rules` is an object (well-formed per the RL; don't over-validate).
4. `UNKNOWN_SESSION`: the session_id has no SESSION_START (any type except SESSION_START).
5. `UNKNOWN_ACCOUNT`: a money event's `account_id` ∉ accounts; or `rail == INTERNAL` and `counterparty.account_id` ∉ accounts.
6. Only then the 409 checks, inside the session (§3).

Extra unknown fields: ignore them (never an error).

## 3. Session state and the ordering engine (out-of-order 12, idempotency 9, concurrency 12, isolation 6)

```python
class SessionState:
    config, gap_s, hold_cap
    accounts: dict[str, Account]          # ledger
    ruleset: CompiledRuleset | None       # live; None => default only (failed SESSION_START)
    default: {decision, reason}
    next_seq: int                         # next seq to process (2 after SESSION_START)
    received: dict[int, Entry]            # seq -> Entry(payload_key, event, future, compile_task)
    results: dict[int, (status, body)]    # processed seqs (200s and 422s)
    given_up: set[int]
    missing_since: dict[int, float]       # monotonic time the gap was first observed
    history: list[Event]                  # processed valid events in seq order (for features)
    holds: dict[int, Hold]                # seq -> open hold {account, amount, internal_to}
    hold_count: dict[(date, hour), int]
    confirmed_fraud: set[str]             # payee account ids
    lock: asyncio.Lock                    # guards the drain loop
    timer_task: asyncio.Task | None
```

`SessionStore`: `dict[session_id, SessionState]`. Sessions are fully isolated, with no shared mutable state except the global compile cache (which is pure).

### 3.1 submit(event) — runs synchronously until the await (asyncio is single-threaded, so this block is atomic)

```
key = canonical_payload(event)   # projection of the KNOWN schema fields for this type (envelope minus received_at, plus type fields,
                                 # nested blocks restricted to their known keys), json.dumps(sort_keys=True, separators=(",",":"))
                                 # unknown extra fields and received_at do NOT count (D-3)
if seq in results:        return results[seq] if key == results_key[seq] else 409 PAYLOAD_MISMATCH
if seq in received:       if key != received[seq].key: 409 PAYLOAD_MISMATCH  else await the SAME future
if seq in given_up or seq < next_seq:  return 409 STALE_SEQ
received[seq] = Entry(...); if type == RULES_UPDATE: entry.compile_task = create_task(compile(rules))   # early compile
for k in range(next_seq, seq): missing_since.setdefault(k, now)          # gaps observed now
schedule_drain(); return await entry.future
```

- A duplicate of a still-pending seq **awaits the same future**, so both requests get the identical answer.
- A 400 for a seq never touches `received` or `results`.

### 3.2 drain() — under `session.lock`

```
loop:
  if next_seq in received:
      entry = received[next_seq]            # do NOT pop yet: while it is being processed (a RULES_UPDATE may await
                                            # its compile for up to 4 s), a duplicate must still find it in `received`
                                            # and await the same future (or get 409 on a different payload)
      status, body = await process(entry)   # only RULES_UPDATE awaits (its compile task)
      results[next_seq] = (status, body); results_key[...] = entry.key
      del received[next_seq]                # only after the result is stored
      if not entry.future.done(): entry.future.set_result((status, body))
      next_seq += 1; continue
  if received is empty: break                      # nothing is waiting; no timer needed
  # head-of-line gap: next_seq missing while later seqs wait
  deadline = missing_since[next_seq] + gap_s
  if now >= deadline: given_up.add(next_seq); next_seq += 1; continue
  ensure timer_task sleeps until deadline, then calls drain() again; break
```

- **Gap rule (D-2):** `missing_since[k]` is set the first time any seq > k arrives while k is unreceived. k is given up at `missing_since[k] + gap_timeout_ms`. Consecutive missing seqs share their deadline, so a waiting request is never held longer than ≈ gap_timeout (1.5 s) + processing. That keeps us well under 8 s.
- A late copy of a given-up seq (it arrives ≥ 4 s later) → `409 STALE_SEQ`.
- A gap only exists while something later is waiting. An event that is dropped with nothing behind it never blocks anyone.
- SESSION_START is processed directly in the handler (the grader sends it alone). **Before awaiting the compile**, it creates the state and registers `received[1] = Entry(key, future)`, so a duplicate seq 1 that arrives during the compile awaits the same future (a different payload → 409). It then awaits the compile, stores the result for seq 1 (ACK or 422), removes `received[1]`, resolves the future, and sets `next_seq = 2`. A later duplicate SESSION_START → stored result. A different payload → 409 PAYLOAD_MISMATCH.
- SESSION_END → ACK. Keep the session after it (for duplicates and late copies). Evict sessions idle for more than 2 hours by a background sweep, to bound memory over the 4-day uptime.

### 3.3 process(entry) — deterministic, in seq order

```
match type:
  SESSION_START (only via handler)   → see above
  RULES_UPDATE  → compiled = await entry.compile_task
                  ok   → session.ruleset = compiled; ACK
                  fail → keep the previous ruleset; 422 COMPILATION_FAILED (stored)
  money event   → pipeline.run(session, event)        (PIPELINE §4)
  ANALYST_VERDICT → pipeline.verdict(session, event); ACK
  other         → ACK
history.append(event)    # EVERY processed valid event, including RULES_UPDATE/verdicts (harmless) — after computing its own response
```

The history append comes **after** the event's own facts are computed. Features that "include the current event" handle that explicitly (`FEATURES.md`).

### 3.4 Safety nets
- Wrap `process` in try/except. On an unexpected exception, log it and return a best-effort answer that keeps the night moving: for a money event, the default ruleset decision through steps 5–7; otherwise ACK. **Never let the future hang.** A hung future means an 8 s timeout and a stuck night.
- The handler awaits with **`asyncio.wait_for(asyncio.shield(entry.future), 7.5)`**. Without `shield`, a timeout (or Starlette cancelling the handler when the client disconnects) **cancels the shared future**: every duplicate waiter gets CancelledError, and drain's later `set_result` raises InvalidStateError and kills the night. Guard every `set_result` with `if not fut.done()`. The drain loop and the timer task must never be cancelled by a request handler; spawn them as independent tasks (`asyncio.create_task`) and keep a reference to them.

## 4. Money pipeline (PS §10.2) — `pipeline.run`

```
acct = accounts[account_id]
if type in (SALARY_CREDIT, REMITTANCE_IN):
    acct.available += amount
    return APPROVE, ["NONE"], [], [], balance_after=acct.available, facts omitted
if acct.frozen:                   return DECLINE ["ACCOUNT_FROZEN"], [], [], balance_after=acct.available
if acct.available < amount:       return DECLINE ["INSUFFICIENT_FUNDS"], [], [], balance_after=acct.available
ctx    = FactContext(session, event, balance_before=acct.available)
facts  = collect_facts(ruleset, ctx)            # every fact read by any ENABLED rule (null if missing)
result = evaluate(ruleset, ctx)                 # -> decision, reason_codes, matched_rules, matched_decline_freeze
# step 5
if result.decision == HOLD:
    hk = (ts.date(), ts.hour)                   # Dhaka
    if hold_count[hk] >= hold_cap: decision = APPROVE; reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
    else: hold_count[hk] += 1
# step 6
actions = [FREEZE(account_id)] if decision == DECLINE and any matched DECLINE rule has freeze else []
if actions: acct.frozen = True
# step 7
APPROVE → acct.available -= amount; if INTERNAL: accounts[cp].available += amount
HOLD    → acct.available -= amount; holds[seq] = Hold(account_id, amount, internal_to=cp if INTERNAL)
DECLINE → nothing
balance_after = acct.available
```

### 4.1 Rule evaluation (combining strategy, D-1)

```
rules = sorted(enabled rules, key=(priority, id))      # id by codepoint: plain str compare
matched = []
for r in rules:
    if eval(r.when): matched.append(r); if r.stop: break
if not matched: decision, reasons = default.decision, [default.reason]
else:
    decision = max severity of matched decisions   (DECLINE > HOLD > APPROVE)
    reasons  = ordered-unique([r.reason for r in matched])   then drop "NONE" if anything else remains
matched_rules = [r.id for r in matched]
```

**This is the one under-specified rule in the spec.** Put it behind `COMBINE_STRATEGY` (an env var or constant) with these variants:
- `severity` (default above),
- `first_match` (first matched rule decides; reasons of matched rules),
- `severity_reasons_of_winner` (only the reasons of rules whose decision == the final one).

Record the final choice in the decisions log (HANDOFF.md §4, D-1). With one rule matched, all three agree (as in Night 0).

### 4.2 Verdict (PS §10.4)
```
ref = ref_seq
if ref in holds (open) and results[ref].decision == HOLD:
    h = holds.pop(ref)
    FRAUD → accounts[h.account].available += h.amount
    LEGIT → (available already reduced) ; if h.internal_to: accounts[h.internal_to].available += h.amount
if verdict == FRAUD and processed_event(ref).type == TRANSFER: confirmed_fraud.add(cp.account_id)
→ ACK
```
`processed_event(ref)` means it is in history. A given-up, future or never-seen seq has no effect.

### 4.3 Ledger details that are easy to get wrong
- A HOLD turned into APPROVE at step 5 **debits** like any approve. If INTERNAL, it also credits the receiver.
- The receiver of an INTERNAL transfer is credited **even if it is frozen** (money in is always credited).
- Funds check is strict `available < amount`; equal amounts pass.
- **History keeps every processed event whatever its decision.** Declined, frozen and insufficient-funds transfers all count in out_count / out_sum / tr_max and the rest. Never filter features to approved events.
- `explanation` is on every money event, money-in included.
- The timer is driven by `loop.call_later` / a sleeping task, never by "the next arrival notices it". Use `config.gap_timeout_ms` from the session, never a hard-coded 1500.
- A 400-invalid arrival must not touch `missing_since` or timers.

## 5. Response building

- Non-money (and RULES_UPDATE ok, SESSION_START ok, verdict): exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- Money: always include `decision, reason_codes, matched_rules, actions, balance_after, explanation`. Include `facts` only when the event reached the engine (step 4); otherwise `{}`.
- Errors: `JSONResponse(status, {"error": CODE})`.
- `explanation`, Night 0 style: `"HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, …"`. System-code paths: `"DECLINE: account A-113 is frozen"`, and so on.
- Use the same JSON serializer everywhere. Python `None` → `null`. Never emit NaN or floats (all values are ints).

## 6. Concurrency notes
- One event loop, one process. Per-session `asyncio.Lock` around drain. A different session never waits on this lock.
- Rush hour (≈30 simultaneous requests for one account): they all land in `received` and drain strictly in seq order, so balances are exact by construction.
- The LLM compile is the only slow await. It runs as a task started at **arrival**, so out-of-order RULES_UPDATEs start compiling early. Other sessions keep flowing while it runs.
