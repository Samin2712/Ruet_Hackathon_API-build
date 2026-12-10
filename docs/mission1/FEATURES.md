# FEATURES & FACTS — exact semantics (facts are worth 18 marks, the largest dimension)

Every value here is graded **separately** inside `facts`. Get each one exactly right.

## 1. Fact name resolution (`facts.py`)

```
resolve(name, ctx) -> value | MISSING
  name in EVENT_FIELDS      -> dotted lookup in the current event (absent or null -> MISSING; "" is present)
  name in BUILTINS          -> builtin(name, ctx)
  name in FEATURE_REGISTRY  -> compute_feature(spec, ctx)
  otherwise                 -> MISSING   (anything the keyword table does not define)
```

`EVENT_FIELDS` is the whitelist from the keyword table (D-4): event.type, amount, account_id, customer.id, customer.segment, customer.age_band, customer.account_age_days, customer.last_active_days, customer.avg_monthly_out, customer.home_geo, geo, device_id, rail, memo, counterparty.account_id, counterparty.bank, counterparty.name, counterparty.first_seen, agent_id, card_id, merchant.id, merchant.category, merchant.country, entry_mode, biller_category, source, source_country, success, old_device_id, new_device_id, method, beneficiary.account_id, beneficiary.bank, beneficiary.name, ref_seq, verdict (all prefixed with `event.`).

### facts output (`collect_facts`)
- Walk the `when` tree of **every enabled rule** in the live ruleset (including rules after a stop and rules that didn't match). Collect the leaf fact names.
- Output `{name: value or null}` for names that are **built-ins or features** (`account.*`, `txn.*`, `counterparty.*`, `f.*`) **and** are in the keyword table.
- **Exclude `event.*`.** Exclude unknown names (or output them as null; they aren't graded. We exclude them.)
- Only on money-out events that reached step 4.

## 2. Built-in facts (money-out events only, unless noted)

| fact | value |
|---|---|
| `account.balance` | available balance of `account_id` **just before** this event (int) |
| `txn.hour` | hour of `ts` on the Dhaka clock, 0–23. ts is always `+06:00`, so it's the HH of the string (still convert, for safety) |
| `txn.geo_is_home` | `event.geo == customer.home_geo` (exact string compare). Only for money-out events that **carry `geo`** (TRANSFER, MFS_CASHOUT); MISSING for CARD_TXN and BILL_PAY |
| `txn.amount_pct_of_monthly_avg` | `amount * 100 // max(1, avg_monthly_out)` (integer floor; both positive) |
| `counterparty.is_new` | TRANSFER only: `first_seen is None` → bool. MISSING on other types |
| `counterparty.first_seen_days` | TRANSFER only: `(dhaka_date(ts) - date(first_seen)).days`. MISSING if first_seen is null |
| `counterparty.confirmed_fraud` | TRANSFER only: `cp.account_id in session.confirmed_fraud` → bool (false, not missing, when unconfirmed) |
| `counterparty.mins_since_beneficiary_add` | TRANSFER only: the latest history event with type BENEFICIARY_ADD, same `customer.id`, and `beneficiary.account_id == counterparty.account_id` → `floor((ts - that.ts)/60s)`. MISSING if none |

These are MISSING on money-in events, but rules never run on money-in events anyway.

## 3. Feature registry (`features.py`)

One generic engine plus a declarative table. Columns:
- **agg**: `count` | `sum` (of amount; skip events without amount) | `max` (of amount) | `distinct` (count of distinct values of a field, keyed by `(type(v).__name__, v)`) | `latest_field` (a field of the latest matching event) | `mins_since` (whole minutes since the latest matching event).
- **types**: event types that count.
- **key**: the path that must equal the current event's value at the same path. If the current event has no value there → **MISSING**. A past event with no value there never counts.
- **filter**: an extra predicate on the past event.
- **W**: window in minutes. Past ts ∈ `[t − W, t]` (inclusive). `None` = no window (all history).
- **cur**: whether the current event also counts *if it qualifies* (type ∈ types and filter true).
- **empty**: value when nothing counts: `0` or `MISSING`.

`OUT4 = {TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}`

| keyword | agg | types | key | filter | W | cur | empty |
|---|---|---|---|---|---|---|---|
| f.agents_90m | distinct agent_id | MFS_CASHOUT | account_id | – | 90 | **yes** | 0 |
| f.bills_20m | count | BILL_PAY | account_id | – | 20 | no | 0 |
| f.card_30m | count | CARD_TXN | card_id | – | 30 | no | 0 |
| f.card_cnt_5m | count | CARD_TXN | card_id | – | 5 | no | 0 |
| f.card_count_10m | count | CARD_TXN | card_id | – | 10 | no | 0 |
| f.card_max_120m | max | CARD_TXN | card_id | – | 120 | **yes** | MISSING |
| f.card_max_30m | max | CARD_TXN | card_id | – | 30 | no | MISSING |
| f.card_txn_15m | count | CARD_TXN | card_id | – | 15 | no | 0 |
| f.cash_count_60m | count | MFS_CASHOUT | customer.id | – | 60 | no | 0 |
| f.cash_max_45m | max | MFS_CASHOUT | account_id | – | 45 | no | MISSING |
| f.cashouts_10m | count | MFS_CASHOUT | account_id | – | 10 | no | 0 |
| f.cp_senders_30m | distinct account_id | TRANSFER | counterparty.account_id | – | 30 | **yes** | 0 |
| f.cust_amt_60m | sum | TRANSFER, LOGIN | customer.id | – | 60 | no | 0 |
| f.dev_big_60m | count | TRANSFER, MFS_CASHOUT | device_id | amount ≥ 10000 | 60 | no | 0 |
| f.dev_fail_30m | count | LOGIN | device_id | success is False | 30 | no | 0 |
| f.dev_people_60m | distinct customer.id | LOGIN, TRANSFER | device_id | – | 60 | no | 0 |
| f.devices_60m | distinct device_id | LOGIN | customer.id | – | 60 | no | 0 |
| f.failed_25m | count | LOGIN | customer.id | success is False | 25 | no | 0 |
| f.failed_logins_{20,30,45,60}m | count | LOGIN | customer.id | success is False | N | no | 0 |
| f.last_memo | latest_field memo | TRANSFER | account_id | – | None | no | MISSING |
| f.last_out_memo | latest_field memo | TRANSFER, MFS_CASHOUT | account_id | – | None | no | MISSING |
| f.last_reset_method | latest_field method | PASSWORD_RESET | customer.id | – | None | no | MISSING |
| f.mins_since_device_change | mins_since | DEVICE_CHANGE | customer.id | – | None | no | MISSING |
| f.mins_since_fail | mins_since | LOGIN | customer.id | success is False | None | no | MISSING |
| f.mins_since_login | mins_since | LOGIN | customer.id | success is True | None | no | MISSING |
| f.mins_since_out | mins_since | OUT4 | account_id | – | None | no | MISSING |
| f.mins_since_reset | mins_since | PASSWORD_RESET | customer.id | – | None | no | MISSING |
| f.mins_since_sim_swap | mins_since | SIM_SWAP | customer.id | – | None | no | MISSING |
| f.new_device | latest_field new_device_id | DEVICE_CHANGE | customer.id | – | None | no | MISSING |
| f.out_cnt_60m | count | OUT4 | account_id | – | 60 | no | 0 |
| f.out_count_{10,15,20,25,30}m | count | OUT4 | account_id | – | N | no | 0 |
| f.out_new_sum_90m | sum | TRANSFER | account_id | counterparty.first_seen missing/null | 90 | no | 0 |
| f.out_sum_30m_inc | sum | OUT4 | account_id | – | 30 | **yes** | 0 |
| f.out_sum_{15,30,60,90}m | sum | OUT4 | account_id | – | N | no | 0 |
| f.payers_60m | distinct account_id | TRANSFER | counterparty.account_id | – | 60 | no | 0 |
| f.senders_15m | distinct account_id | TRANSFER | counterparty.account_id | – | 15 | **yes** | 0 |
| f.senders_to_cp_60m | distinct account_id | TRANSFER | counterparty.account_id | – | 60 | **yes** | 0 |
| f.small_card_10m | count | CARD_TXN | card_id | amount ≤ 100 | 10 | no | 0 |
| f.tr_max_60m | max | TRANSFER | account_id | – | 60 | no | MISSING |

Only these windows exist. `f.failed_logins_50m` or `f.out_count_45m` are **not** keywords → MISSING.

### Traps to unit-test
1. **Key missing on the current event → MISSING (null), not 0.** For example, `f.card_30m` on a TRANSFER is null, and `f.dev_big_60m` on CARD_TXN or BILL_PAY (no device_id) is null. Of the money-out types, only TRANSFER carries `device_id`.
2. MFS_CASHOUT has no `device_id`, so past cash-outs never count toward `f.dev_big_60m`.
3. LOGIN has no `amount`, so `f.cust_amt_60m` sums transfers only.
4. `latest_field`: take the **single latest** matching event. If *that* event has no memo (absent/null) → MISSING. Do not fall back to an older event.
5. `distinct` counts different types as different values; a value None/absent is not counted (the key rule applies to `key`; for the distinct field, skip events without it).
6. Window inclusive at both ends, using whole-second ts: `t - W*60 <= past.ts <= t`.
7. `mins_since` = `int((t - past.ts).total_seconds() // 60)`.
8. History = processed, valid, non-duplicate events in seq order, **whatever decision they got** (declined, frozen and insufficient-funds events all count). Given-up and 400 events are absent.
9. Features are computed against history at the moment of processing. Since we process strictly in seq order, history is exactly "everything with a lower seq that we processed".
10. Python: `success is False`, not `== 0`. Amount filters only on int amounts.

## 4. Operators (`evaluator.py`) — strict typing helpers

```python
def jtype(v):  # JSON type tag
    if v is None: return "null"
    if isinstance(v, bool): return "bool"
    if isinstance(v, int): return "int"
    if isinstance(v, str): return "str"
    if isinstance(v, list): return "list"
    if isinstance(v, dict): return "obj"
    return "other"   # floats should never appear; treat as other
```
- `eq/neq`: fact present and `jtype(fact) == jtype(value)` (and the value is not null), then `==` / `!=`; otherwise False.
- `gt/gte/lt/lte`: both `jtype == "int"`; otherwise False.
- `in/not_in`: value is a list, and the fact is present and scalar; `any(jtype(e)==jtype(f) and e==f for e in value)` / `not any(...)`; a non-list value → False.
- `contains_any`: the fact is a str and the value is a list; `nf = unicodedata.normalize("NFC", f).lower()`; elements that are str: `normalize(NFC,e).lower() in nf`; non-str elements never match; an empty list → False.
- `is_missing`: fact MISSING or None → True.
- Unknown op → False (never raise).
- Combinators: `all([])` True, `any([])` False, `not`.
