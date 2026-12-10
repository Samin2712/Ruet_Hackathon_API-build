# SPEC DIGEST — Night Watch (Mission 01)

This digest puts every rule from the three source documents in one place, so the builder never has to open a PDF.
If this digest and a PDF disagree, **the PDF wins**. Report the mismatch in the decisions log (`HANDOFF.md` §4).

Sources:
- `problem_set/Night_Watch_Problem_Statement.pdf` (**PS §n**)
- `problem_set/Night_Watch_Rule_Language.pdf` (**RL §n**)
- `problem_set/Night_Watch_Night_0.json` (practice night P-03)
- `Byte-City-Rulebook.pdf` (contest rules)

---

## 1. What we build (PS §2, §5)

- One public HTTPS service with exactly two graded endpoints:
  - `GET /health` returns HTTP 200 with `{"status":"ok"}`. The grader waits up to 90 s for it before the first night.
  - `POST /decide` takes one event as JSON and returns one JSON response. Every event type uses this route.
- State is kept **per `session_id`** (one session = one simulated night). Nothing carries over between nights.
- No callbacks and no polling: every answer goes back synchronously in the HTTP response.
- The service must be **deterministic**: the same night always gives the same responses.
- No frontend is required or judged.

## 2. HTTP behaviour (PS §5.1, §12)

| Our reply | How the grader treats it |
|---|---|
| 200 + valid body | Compared with the expected answer, field by field |
| 400/409 + `{"error":CODE}` | Correct only if the expected answer is that same error |
| 422 `COMPILATION_FAILED` | Allowed only on SESSION_START / RULES_UPDATE. Never the expected answer, so it always fails that event |
| any other status, or a body that is not JSON | Every check on that event fails |
| no reply within **8 s** | Timeout: every check fails, and the event has **no effect on money** |
| server down | Every check fails until the server is back. There are no reruns |

## 3. How a night runs (PS §6)

- Events are numbered `seq = 1..N`. `seq=1` is always `SESSION_START`, `seq=N` is always `SESSION_END`.
- The grader sends SESSION_START **alone** and waits for our ACK before sending anything else for that night.
- **Several nights run at the same time.**
- Events can arrive **out of order**, **twice** (same seq, same payload), **late**, or **never**.
- A duplicate must get **exactly the response we gave that seq the first time**, even if the rules changed since.
- Timing values:
  - gap timeout `config.gap_timeout_ms` = 1500 ms in every night
  - stagger inside an out-of-order wave ≤ 100 ms
  - a late copy of a dropped event arrives **≥ 4 s after its slot was given up**
  - rush hour: up to about 30 concurrent requests
- Consequences: if we let an attack through, the attacker may come back later in the same night. The night's path depends on our answers.

## 4. Request schema (PS §7)

Envelope on every event:

| field | type | notes |
|---|---|---|
| `session_id` | string | |
| `seq` | integer | the event's identity and its place in the night |
| `type` | string | one of the event types below |
| `ts` | timestamp | when the event happened. **Strictly increasing with seq** |
| `received_at` | timestamp | ≥ ts, in no particular order. **No rule and no pipeline step uses it** |

Timestamps always look like `YYYY-MM-DDTHH:MM:SS+06:00` (whole seconds, Dhaka time).
Fields not listed may appear on any event; **ignore them**.

| type | fields besides the envelope |
|---|---|
| ANALYST_VERDICT | `ref_seq` (int), `verdict` (FRAUD/LEGIT) |
| BENEFICIARY_ADD | `customer`, `beneficiary` |
| BILL_PAY | `customer`, `account_id`, `amount`, `biller_category` |
| CARD_TXN | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` (ONLINE/POS) |
| DEVICE_CHANGE | `customer`, `old_device_id`, `new_device_id` |
| LOGIN | `customer`, `device_id`, `geo`, `success` (bool) |
| MFS_CASHOUT | `customer`, `account_id`, `amount`, `agent_id`, `geo`, `memo` (optional) |
| PASSWORD_RESET | `customer`, `device_id`, `method` (open string) |
| REMITTANCE_IN | `customer`, `account_id`, `amount`, `source_country` |
| RULES_UPDATE | `rules` (a complete new ruleset) |
| SALARY_CREDIT | `customer`, `account_id`, `amount`, `source` |
| SESSION_END | – |
| SESSION_START | `config` |
| SIM_SWAP | `customer` |
| TRANSFER | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty`, `memo` (optional) |

Every listed field is **required**, except `memo`, which may be absent or `null`.

Field rules:
- `amount`: positive integer (whole Taka).
- `rail`: one of `NPSB, BEFTN, RTGS, INTERNAL`. On INTERNAL, `counterparty.account_id` is another `A-` account of the night.
- `account_id` is always one of `config.accounts` and always belongs to the event's customer. If it is not in `config.accounts` → UNKNOWN_ACCOUNT.
- `customer` block: `id` (str), `segment` (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL), `age_band` (18-25, 26-35, 36-45, 46-59, 60+), `account_age_days` (int), `last_active_days` (int), `avg_monthly_out` (int, may be 0), `home_geo` (str). The profile never changes within a night. Each customer owns exactly one account.
- `counterparty`: `account_id` (`A-…` or `X-…`), `bank`, `name`, `first_seen` (`YYYY-MM-DD` or `null`; **the key itself is required**).
- `beneficiary`: `account_id`, `bank`, `name`.
- `merchant`: `id`, `category`, `country`.
- `config` (SESSION_START): `night_start`, `night_end` (timestamps), `hold_capacity_per_hour` (int), `gap_timeout_ms` (int), `accounts` (array of `{account_id, customer_id, balance}`), `rules` (ruleset).

## 5. Response schema (PS §8)

```json
{
  "decision": "APPROVE|HOLD|DECLINE|ACK",
  "reason_codes": ["..."],
  "matched_rules": ["rule id", "..."],
  "actions": [{"type":"FREEZE","account_id":"A-…"}],
  "balance_after": 12345,
  "facts": {"fact name": "value"},
  "explanation": "string"
}
```

- `decision`: APPROVE/HOLD/DECLINE for money-out events, APPROVE for money coming in, ACK for everything else.
- `reason_codes`: from the matched rules, or one system code from the pipeline. **Order matters.** Use `["NONE"]` when there is nothing to report.
- `matched_rules`: rule ids in evaluation order; `[]` if no rule matched or rules were not evaluated.
- `actions`: `[]` or exactly one FREEZE.
- `balance_after`: the **available** balance of `account_id` after this event. Money events only; omit it or send null otherwise.
- `facts`: on every response that **reached the rule engine**, the value of **every feature and built-in fact that an enabled rule of the live ruleset reads**, computed for this event, with `null` for a missing value. **Never echo `event.*`**, disabled rules' facts, or features no rule reads. Names that are not in the keyword table are not graded (echo null or leave them out). Responses that did not reach the engine may omit `facts` or send `{}`.
- `explanation`: required on every money event. Not scored.
- Every non-money event gets exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- Enum values must match exactly. Extra fields are ignored.

Reason codes. Fraud families (set by rules): `ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE`.
System codes (set by the pipeline, never by rules): `ACCOUNT_FROZEN, INSUFFICIENT_FUNDS, HOLD_CAPACITY_EXCEEDED`.

## 6. Errors (PS §8.4)

| status | error | when |
|---|---|---|
| 400 | MALFORMED_JSON | body is not valid JSON, or not a JSON object |
| 400 | MISSING_FIELD | a required field is absent or `null` |
| 400 | INVALID_FIELD | wrong type or impossible value: non-integer or non-positive amount, unknown rail, malformed timestamp, … |
| 400 | UNKNOWN_TYPE | `type` is not one of the event types |
| 400 | UNKNOWN_SESSION | `session_id` has had no SESSION_START |
| 400 | UNKNOWN_ACCOUNT | a money event's `account_id`, or an INTERNAL transfer's `counterparty.account_id`, is not in `config.accounts` |
| 409 | PAYLOAD_MISMATCH | a seq we already have arrives with a different payload |
| 409 | STALE_SEQ | the event arrives after the night has already moved past its seq without it |
| 422 | COMPILATION_FAILED | we could not compile a valid SESSION_START / RULES_UPDATE |

- Every invalid test event has **exactly one** problem.
- A 400 event changes no state, is not stored, and **does not take its seq's turn**. The grader later sends a valid event with that seq, or never does.
- A 422 **does** take its seq's turn, and a duplicate of it gets the same 422.

## 7. Bank mechanics (PS §10)

- **Money in** = SALARY_CREDIT, REMITTANCE_IN. **Money out** = every other type that carries an `amount` (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY). "Money events" means both kinds.
- Each `A-` account starts with `config.accounts[].balance`.
- **Available balance** = what is left after every approved debit, every reserved hold and every credit so far.
- APPROVE on money-out → debit. HOLD → **reserve** (lowers available) until an analyst decides. DECLINE → no change.
- Money coming in is **always** credited, even into a frozen account.
- An approved INTERNAL transfer credits the receiving `A-` account immediately. A held one credits it only on a later LEGIT.

### Decision pipeline (PS §10.2). Applies to every valid, new money event

The first step that produces a response ends the pipeline, except that steps 5–7 always follow step 4.

1. **Money in**: credit; respond APPROVE `["NONE"]`. No rules.
2. **Frozen**: `account_id` frozen → DECLINE `["ACCOUNT_FROZEN"]`.
3. **Funds**: available < amount → DECLINE `["INSUFFICIENT_FUNDS"]`.
4. **Rule engine**: evaluate the live ruleset.
5. **Hold capacity**: if the decision is HOLD and this hour's capacity is used up → decision becomes APPROVE and `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`. `matched_rules` is unchanged.
6. **Freeze**: if the final decision is DECLINE and **any** matched DECLINE rule has `freeze:true` → `actions=[{"type":"FREEZE","account_id":<account_id>}]` and the account is frozen. Otherwise `actions=[]`.
7. **Apply and store**: apply the money effect, set `balance_after`, and store the response under its seq.

Responses from steps 2 and 3 have `matched_rules: []` and `actions: []` and are stored like any other response. Non-money events skip every step.

### Hold capacity (PS §10.3)
- At most `hold_capacity_per_hour` holds per hour, **by the Dhaka clock hour in which the held event happened** (its `ts`).
- Only **final** HOLDs use capacity. A HOLD turned into APPROVE at step 5 does not.
- Capacity never comes back during that hour, not even when an analyst resolves a hold.

### Analyst verdicts (PS §10.4)
- `ref_seq` names an earlier event of the same night.
- If the stored decision for that event was HOLD **and the hold is still open**:
  - FRAUD → release the reserve (available goes back up).
  - LEGIT → capture it (a final debit). On INTERNAL, also credit the receiver.
- In every other case there is **no money effect**: not a HOLD, already resolved, never processed, given up, still in the future, or not a money event.
- A **FRAUD verdict on a TRANSFER** marks its payee (`counterparty.account_id`) as a confirmed fraudster, **whatever we decided** about that transfer. From then on `counterparty.confirmed_fraud = true` for every transfer to that payee. A repeated verdict changes nothing more.
- The verdict event itself gets the plain ACK.

### Freeze (PS §10.5)
- Every later money-out event from a frozen account is declined at step 2. Money coming in is not affected. A freeze lasts for the rest of the night.

## 8. Scoring (PS §11)

Each graded field is one check: HTTP status / error code, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and **each value inside `facts`**.

| Dimension | Marks |
|---|---|
| Facts & features | 18 |
| Rule engine | 14 |
| Concurrency | 12 |
| Out-of-order handling | 12 |
| Consequences (Taka) | 12 |
| Ledger | 10 |
| Idempotency | 9 |
| Validation | 7 |
| Isolation | 6 |

- We are graded against **our own night**: after a wrong answer, later checks are judged against what a correct service would say given our earlier answers.
- Rules are graded **by their effect**. There is no separate mark for the translation.
- Taka saved = fraud Taka held or declined − 1.5 × legit Taka held or declined, divided by the same number for a correct service, clipped to 0..1. **Applying the official rules exactly scores 1.** Never add fraud checks of our own.
- Ranking: total score → total Taka saved → explanation video.

## 9. The rule language (RL §1)

Ruleset (JSON): `{version, default:{decision, reason}, rules:[{id, priority, enabled, text}]}`. The **only** English part is `text`.

Compiled rule: `{id, when: condition, then:{decision, reason, freeze}, stop}`.
`condition` is one of `{fact, op, value}`, `{all:[…]}`, `{any:[…]}`, or `{not: c}`.

- `priority`: **lower is evaluated first**. Ties are broken by `id` in ascending codepoint order.
- `enabled:false`: the rule is skipped completely (no evaluation, and its facts are not output).
- `then.freeze`: only on DECLINE rules. False unless the text says it.
- `stop`: if this rule **matches**, no later rule is evaluated. A stop rule that does not match has no effect. The text always says it.
- `default`: `{decision, reason}` used when no rule matches.
- Rulesets from the grader are always well-formed: at most 5 levels of nesting, and texts follow RL §1.7. We never need to validate a ruleset. A rule may, **on purpose**, mention something the keyword table does not define.
- The ruleset in force for an event is the one from SESSION_START or from the **latest RULES_UPDATE before it** (in seq order).

### Conditions
- `all` true when every child is true (an empty `all` is true). `any` true when at least one child is true (an empty `any` is false). `not` negates.
- Every condition is exactly true or false. **Nothing ever raises an error.**

### Operators (RL §1.4)
| op | value | true when |
|---|---|---|
| eq / neq | same JSON type as the fact | equal / not equal. Strings compared exactly (case-sensitive, no trim) |
| gt, gte, lt, lte | integer | numeric comparison. The fact must be a number |
| in / not_in | array | the fact equals one / none of the elements. Empty array: `in` false, `not_in` true |
| contains_any | array of strings | after **Unicode NFC + lower-casing both sides**, the fact contains at least one element as a substring. Empty array → false. An `""` element matches any present string |
| is_missing | ignored | the fact is missing or null |

- **For every op except is_missing, the leaf is FALSE if the fact is missing, null, or of a type the op/value does not accept. This includes `neq` and `not_in`.** A surrounding `not` then turns it into true, and that is intended.
- Types are strict: **booleans are not numbers**. `counterparty.is_new eq 1` never matches.
- In `in`/`not_in`, an element of a different type never equals the fact.
- `contains_any` on a non-string fact is false.
- Every number is a whole number and may be larger than 32 bits.
- Anything the keyword table does not define counts as missing. A fact that does not apply to the event (e.g. the merchant category on a TRANSFER) is missing.

### Facts (RL §1.5)
Three kinds of fact:
1. `event.<path>`: a field of the **current** event by dotted path. Absent or `null` → missing. `""` is present. Array elements cannot be addressed.
2. Built-in facts: see `FEATURES.md` §2.
3. Features `f.<name>`: see `FEATURES.md` §3.

### How a feature is computed (RL §1.6)
1. **History** = every valid, non-duplicate event **already processed** in this night, in seq order, whatever decision it got. Lost, invalid and duplicate events are not in it.
2. A feature sees everything that already happened tonight, including events from before the RULES_UPDATE whose rule first reads it.
3. A past event counts only if it has the **same value at the feature's key** as the current event. If the current event has no value there, the feature is **missing**. A past event with no value there never counts.
4. "In the W minutes before this event (both ends included)" means `ts ∈ [t−W, t]`. "Minutes since" means whole minutes, rounded down.
5. A rule that mentions something the table does not define reads a **missing** fact. **Never compute it yourself.**
6. Features are computed **only for events that reach the rule engine** (step 4).

### How the desk speaks (RL §1.7). Conventions the compiler can rely on
- No code names. Every fact is named by its meaning, with enough detail that exactly one keyword fits. Outgoing payments are always said with their four kinds.
- Numbers are written in digits, exactly as in the rule (`50000`, `60`, `-5`). Never spelled out, rounded, or written `50k`. "Taka" or "minutes" may follow.
- Open text values (memo words, names, places, merchant/biller categories, reset methods) are in double quotes, exact (case, spacing and Bangla kept).
- Enum values may be said in plain words that fit exactly one value ("sent by RTGS", "elderly customers", "aged 60 or more" = `"60+"`).
- Types: booleans are true/false, null is null. When a value's type differs from the fact's, the type is named: "the number 1", "the string "7000"".
- Boundaries: gte = "X or more" / "at least X". lte = "X or less" / "no more than X". gt = "more than X". lt = "less than X". The desk never says over/under/above/below/up to/within/between/around/about.
- neq = "is not equal to" / "is something other than". not = "it is not the case that …", said once over the whole group. is_missing = "is missing or null". "Unless" is never used.
- Lists: every element, in order. "is one of" = in. "is none of" = not_in (also for a one-element list). "contains any of these, ignoring case: …" = contains_any. An empty list is said explicitly ("one of an empty list of values, which is never true"; "all of an empty list of conditions are met, which is always true").
- Grouping is always explicit: "both … and …", "either … or …", "all of these: …", "any one of these: …", "three things: …".
- Nothing extra: every part of the condition is said, and nothing else.
- Outcome words. Decision: approve / hold (for the analysts) / decline (said even when it equals the default). Reason: "as an account takeover" / "as mule activity" / "as a social engineering scam" / "as card testing" / "as a dormant reactivation" / "with no fraud reason" (NONE). Freeze: "and freeze the account" (otherwise nothing). Stop: "and don't check any further rules" = true, "and keep checking the rest" = false (always said). The words stop/block/reject/flag/allow are never used for an outcome.
- The text decides. Reason codes and memos are only context. Enforce the text exactly, even when it looks like a mistake.

### 422 (RL §1.8)
- Success → plain ACK.
- Failure → `422 {"error":"COMPILATION_FAILED"}`. The event still takes its seq's turn, and a duplicate gets the same 422.
  - Failed SESSION_START: the night exists with its config and accounts but **no rules**. Every event that reaches the rule engine gets the ruleset's `default`.
  - Failed RULES_UPDATE: the **previous ruleset stays in force**.
- **Compiling counts towards the 8 s limit.**

## 10. Night 0 (P-03), the worked example

- seq1 SESSION_START. A-113 has 80000. Hold cap 5/h. Rule R-ATO-02.
- seq2 LOGIN fail (22:40). seq3 LOGIN fail (23:03). seq4 SIM_SWAP (23:05). **seq 4 is delivered before seq 3** (an ooo wave).
- seq5 RULES_UPDATE: R-ATO-02 said again in new words, plus R-ATO-03.
- seq6 TRANSFER 15000 to the new payee X-771 at 23:20 → `HOLD ["ACCOUNT_TAKEOVER"] ["R-ATO-03"]`, `balance_after 65000`. Facts: `f.mins_since_sim_swap 15, counterparty.is_new true, f.out_count_10m 0, f.failed_logins_45m 2`. `event.amount` is **not** echoed.
- seq7 SESSION_END → ACK.
- Compiled R-2 (from RL §1.7):
```json
[{"id":"R-ATO-02","when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true},
 {"id":"R-ATO-03","when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}]
```

## 11. Contest rules that affect the build (Rulebook §3.1, §4.1)

- Build window: 10 Dec 2026, 6:00 PM – 10:00 PM BST. Submissions lock at 10:00 PM.
- Submit: the public **HTTPS** base URL (no localhost, no expiring tunnels), the GitHub repo plus the **commit hash of the deployed version**, and an explanation video (used for tie-breaks).
- The README must cover **setup, tech stack, and the AI tools used** (AI coding assistants must be listed). Credit every open-source library and model.
- Create a **new GitHub repo after the problem is revealed** and commit regularly. All code must be written during the event.
- **The deployment must stay online and UNCHANGED until 14 Dec 10:00 PM.** Changing it after the deadline sets the score to zero. Evaluation runs 10 Dec 10 PM → 12 Dec 10 PM.
- Code may be checked for originality, and any member may be asked to walk through it.
