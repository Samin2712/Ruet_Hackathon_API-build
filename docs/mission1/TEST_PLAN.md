# TEST PLAN

There is no grader during the contest, so **testing is our job** (PS §14). The replay harness is the acceptance test from the first hour, not the last.

## 1. Replay harness — `tools/replay.py` (build it in P0/P1)

```
python tools/replay.py --base-url http://127.0.0.1:8000 problem_set/Night_Watch_Night_0.json tests/scenarios/*.json
```
- Input format: exactly `Night_Watch_Night_0.json` (`deliveries[]` with `event`, `wave`, `block`, `status`, `body`, and top-level `waves[]`).
- Rewrite `session_id` to a fresh unique id per run (e.g. a suffix with a uuid), so reruns don't hit duplicates.
- Sending:
  - `wave == "seq"`: send, **await the response**, then send the next.
  - Consecutive deliveries with the same `wave` != "seq" (e.g. "ooo") and the same `block`: send **concurrently** in file order, staggered by 0–100 ms. Await all of them.
  - Support optional per-delivery `"delay_ms"` (sleep before sending; used for late copies ≥ 4 s) and `"drop": true` (skip; documents a lost event).
  - `"raw_body"` (a string) sends non-JSON bytes, for MALFORMED_JSON.
- Comparison (graded fields only): HTTP status; for errors, `body.error`; for 200s: `decision`, `reason_codes` (ordered), `matched_rules` (ordered), `actions`, `balance_after` (money events only), and **each key of expected `facts` separately**. Extra keys in our facts are allowed only if not in the keyword table (report them as warnings). Ignore `explanation`.
- Output: per-delivery PASS/FAIL with a diff, a summary per dimension tag (`"tag"` on a scenario delivery, optional), and exit code ≠ 0 on any FAIL.
- Also record latency per request; fail anything > 7 s.

## 2. Synthetic scenarios — `tests/scenarios/` (Night 0 covers almost nothing; validator note)

Write each one by hand in the Night_0 format, with expected bodies **computed by hand from the spec** (not by running our own code!). Minimum set:

| file | covers |
|---|---|
| s01_validation.json | every 400 code: MALFORMED_JSON (raw text, array top level), MISSING_FIELD (absent amount; `memo` absent is OK; counterparty without `first_seen` key; null customer.id), INVALID_FIELD (amount 0, -5, 1.5, true, "100"; rail "SWIFT"; ts "2026-12-10 23:00:00"; ts "2026-02-30T…"; success "yes"; segment "VIP"), UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT (own account; INTERNAL counterparty). Then the valid event with the same seq is accepted → shows a 400 doesn't take its turn |
| s02_duplicates.json | duplicate of a RULES_UPDATE (and of SESSION_START) sent **while its compile is still running** → both get the same ACK and it is processed once; duplicate of an APPROVE after a RULES_UPDATE changed the rules → identical first answer; duplicate with only `received_at` changed → same answer; duplicate with an extra unknown field → same answer; same seq with a different amount → 409 PAYLOAD_MISMATCH; concurrent duplicate of a pending (buffered) seq → both get the same answer |
| s03_gap_stale.json | seq k dropped; k+1 delivered → answered after ≈1.5 s with k given up; late copy of k with delay_ms 4500 → 409 STALE_SEQ; a duplicate of that STALE → STALE again |
| s04_ooo_rush.json | 30 TRANSFERs on one account sent concurrently in shuffled order; the balance runs out exactly at the right seq (INSUFFICIENT_FUNDS from there on); balance_after checked on every one |
| s05_freeze.json | a DECLINE rule with freeze → FREEZE action; the next money-out → ACCOUNT_FROZEN; a SALARY_CREDIT into the frozen account is still credited; balance_after correct |
| s06_capacity.json | hold_capacity_per_hour = 2; 3 HOLDs in the same Dhaka hour → the 3rd becomes APPROVE `["HOLD_CAPACITY_EXCEEDED"]` with matched_rules kept and the amount debited; a HOLD in the next hour → HOLD again; a verdict in between does not refund capacity |
| s07_verdicts.json | INTERNAL transfer HOLD → LEGIT credits the receiver; another HOLD → FRAUD releases; a repeated verdict does nothing; a verdict on an APPROVE does nothing to money; a FRAUD verdict on a DECLINED transfer still sets `counterparty.confirmed_fraud` true for the next transfer to that payee (and false for other payees); a verdict on a given-up seq does nothing |
| s08_features.json | one transfer per feature family with exact facts: boundary at exactly t−W (counts) and t−W−1 s (doesn't); include-current features; key-missing → null (card feature on a TRANSFER); last_memo where the latest has a null memo → null; declined events counted in out_count |
| s09_operators.json | rules exercising neq/not_in on missing facts (false), `not` around them (true), "the number 1" vs boolean, contains_any with Bangla + uppercase + empty-string element, an empty `any` / `all`, is_missing, an UNKNOWN fact (reads missing, absent from facts) |
| s10_compile_fail.json | A deliberately untranslatable rule exercises SESSION_START → 422, events get `default`; duplicate SESSION_START → 422 again; RULES_UPDATE failing → 422 with the previous ruleset kept |
| s11_isolation.json | two sessions with the same account ids and the same seqs interleaved concurrently; no cross-talk |
| s12_multi_match.json | two matching rules (HOLD then DECLINE with freeze, no stop) → documents our combine strategy D-1; a stop APPROVE rule before a DECLINE rule → APPROVE |
| s13_default_hold.json | default decision HOLD → no rule matches → HOLD with `[default.reason]`; capacity applies; no freeze ever from the default |

## 3. Unit tests — `pytest -q` (fast, offline, no LLM)

- `test_operators.py`: a truth table per op × {match, no match, missing, null, wrong type, bool-vs-int}.
- `test_features.py`: every registry row, at least 1 positive and 1 empty/missing case, plus the 10 traps in `FEATURES.md` §3.
- `test_builtins.py`: first_seen_days across Dhaka midnight (e.g. ts `2026-12-11T00:30:00+06:00`, first_seen `2026-12-10` → 1); amount_pct floor with avg 0; geo_is_home missing on CARD_TXN.
- `test_ledger.py`: approve/hold/decline, capture/release, INTERNAL credit, frozen receiver.
- `test_ordering.py` (asyncio): out-of-order, duplicate-pending, gap give-up timing (with a fake small gap), STALE.
- `test_validation.py`: a table of bad payloads → codes.
- `test_compiler_offline.py`: the outcome regex parser on every golden text; validator rejects bad ASTs; numbers/quotes cross-check.

## 4. Compiler golden suite (online, costs API calls)

- `python tools/golden.py` compiles every `tests/golden/rules.jsonl` text **with the cache disabled**. It reports accuracy, the diffs, and p50/p99/max latency per text and per 5-rule ruleset in parallel. `--burst 12` mode fires 12 concurrent calls repeatedly, to measure p99 under a grader burst.
- Gates: Night 0 is 100%. Paraphrases are ≥ 95%. **p99 ≤ 2.5 s per call at 12 concurrent** (burst mode). The **max** for a 5-rule ruleset is < 3.5 s.
- Run it 2× to check determinism. Any text that flips between runs gets added to the pre-seeded cache with the verified AST.

## 5. Load / latency
- `tools/load.py`: 10 concurrent nights × 40 events, each with one rush of 30, against the deployed URL. By default one rush runs at a time, matching the contest wave size. Set `--parallel-rushes` to stress overlapping waves. Check that no response is > 3 s (excluding intentional gaps), there are no 5xx, and balances are still exact.

## 6. Deployed smoke test (P7, before the form, and again after submission without redeploying)
1. `curl https://<base>/health` → 200 `{"status":"ok"}`.
2. `replay.py --base-url https://<base> problem_set/Night_Watch_Night_0.json tests/scenarios/*.json` → all PASS.
3. Check the logs for CROSSCHECK_FAIL and exceptions.
4. Set up an external uptime monitor that pings /health every 5 min until 14 Dec 22:00.

## 7. Independent validation

- Run `python tools/judge_check.py --base-url <base>` against a fresh server. The judge checks independent expected balances, byte-identical duplicates, gap timing, strict types, cross-midnight settlement, and shuffled two-session waves through HTTP. Increase `--waves` to repeat the shuffled waves.
- Run `python -m pytest -q tests/test_provider_http.py` to exercise the real SDK against a local HTTP simulation. The test covers a 429 retry, a 503, a timeout, rule retention, and continued operation in a second session during compilation.
- The judge's optional `--live-compiler` probe and the golden benchmark require a server configured with an Anthropic key and a live provider connection, respectively.
