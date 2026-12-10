"""Independent HTTP-only Night Watch judge for the two public endpoints."""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from itertools import groupby
import json
from pathlib import Path
import random
from time import perf_counter
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
DHAKA = timezone(timedelta(hours=6))
START = datetime(2026, 12, 10, 23, 0, tzinfo=DHAKA)
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
RESPONSE_FIELDS = ("decision", "reason_codes", "matched_rules", "actions")
# Built-ins and feature rows from the Rule Language keyword table.
FACT_KEYWORDS = frozenset(
    """
account.balance txn.hour txn.geo_is_home txn.amount_pct_of_monthly_avg
counterparty.is_new counterparty.first_seen_days counterparty.confirmed_fraud
counterparty.mins_since_beneficiary_add
f.agents_90m f.bills_20m f.card_30m f.card_cnt_5m f.card_count_10m f.card_max_120m
f.card_max_30m f.card_txn_15m f.cash_count_60m f.cash_max_45m f.cashouts_10m
f.cp_senders_30m f.cust_amt_60m f.dev_big_60m f.dev_fail_30m f.dev_people_60m
f.devices_60m f.failed_25m f.failed_logins_20m f.failed_logins_30m
f.failed_logins_45m f.failed_logins_60m f.last_memo f.last_out_memo f.last_reset_method
f.mins_since_device_change f.mins_since_fail f.mins_since_login f.mins_since_out
f.mins_since_reset f.mins_since_sim_swap f.new_device f.out_cnt_60m f.out_count_10m
f.out_count_15m f.out_count_20m f.out_count_25m f.out_count_30m f.out_new_sum_90m
f.out_sum_15m f.out_sum_30m f.out_sum_30m_inc f.out_sum_60m f.out_sum_90m
f.payers_60m f.senders_15m f.senders_to_cp_60m f.small_card_10m f.tr_max_60m
""".split()
)


def same(actual, expected, label):
    # JSON equality also keeps booleans distinct from numeric facts.
    if isinstance(expected, bytes):
        equal = actual == expected
    else:
        equal = json.dumps(actual, sort_keys=True) == json.dumps(
            expected, sort_keys=True
        )
    if not equal:
        raise AssertionError(f"{label}: expected {expected!r}, received {actual!r}")


def fixture(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def money(decision, balance, reason="NONE", matched=(), freeze=None, facts=None):
    return {
        "decision": decision,
        "balance_after": balance,
        "reason_codes": [reason],
        "matched_rules": list(matched),
        "actions": [{"type": "FREEZE", "account_id": freeze}] if freeze else [],
        "facts": {} if facts is None else facts,
    }


def check_body(actual, expected, status, label):
    if not isinstance(actual, dict):
        raise AssertionError(f"{label}: expected an object, received {actual!r}")
    if status != 200:
        same(actual.get("error"), expected["error"], f"{label} error code")
        return

    graded = {name: actual[name] for name in RESPONSE_FIELDS if name in actual}
    if "balance_after" in expected:
        explanation = actual.get("explanation")
        if not isinstance(explanation, str) or not explanation:
            raise AssertionError(f"{label}: required explanation is absent")
        graded["balance_after"] = actual.get("balance_after")
    elif actual.get("balance_after") is not None:
        graded["balance_after"] = actual["balance_after"]
    facts = actual.get("facts", {})
    if not isinstance(facts, dict):
        raise AssertionError(f"{label}: expected facts object, received {facts!r}")
    graded["facts"] = {
        name: value
        for name, value in facts.items()
        if name in FACT_KEYWORDS or name.startswith("event.")
    }
    same(graded, {"facts": {}, **expected}, label)


class Judge:
    def __init__(self, client):
        self.client = client
        self.suffix = uuid4().hex
        self.night0 = fixture("problem_set/Night_Watch_Night_0.json")["deliveries"]
        template = next(
            row["event"] for row in self.night0 if row["event"]["type"] == "TRANSFER"
        )
        self.customer = template["customer"]
        self.customer_b = {**self.customer, "id": "C-114"}
        self.payee = template["counterparty"]
        self.texts = {
            row["note"]: row["text"]
            for row in (
                json.loads(line)
                for line in (ROOT / "tests/golden/rules.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            )
        }
        self.latencies = []
        self.case = ""

    def rules(self, *notes, default="APPROVE", disabled=None):
        entries = [
            {
                "id": note,
                "priority": priority,
                "enabled": True,
                "text": self.texts[note],
            }
            for priority, note in enumerate(notes)
        ]
        if disabled:
            entries.append(
                {
                    "id": disabled,
                    "priority": -1,
                    "enabled": False,
                    "text": self.texts[disabled],
                }
            )
        return {
            "version": self.case,
            "default": {"decision": default, "reason": "NONE"},
            "rules": entries,
        }

    def event(self, sid, seq, kind, *, moment=None, **fields):
        stamp = (moment or (START + timedelta(seconds=seq))).isoformat()
        return {
            "session_id": f"{sid}-{self.suffix}",
            "seq": seq,
            "type": kind,
            "ts": stamp,
            "received_at": stamp,
            **fields,
        }

    def opening(self, sid, opening=500, opening_b=200, capacity=2, rules=None):
        return self.event(
            sid,
            1,
            "SESSION_START",
            config={
                "night_start": START.isoformat(),
                "night_end": (START + timedelta(hours=5)).isoformat(),
                "hold_capacity_per_hour": capacity,
                "gap_timeout_ms": 1500,
                "accounts": [
                    {
                        "account_id": "A-113",
                        "customer_id": self.customer["id"],
                        "balance": opening,
                    },
                    {
                        "account_id": "A-114",
                        "customer_id": self.customer_b["id"],
                        "balance": opening_b,
                    },
                ],
                "rules": rules or self.rules(),
            },
        )

    def transfer(self, sid, seq, amount, *, sender_b=False, internal=False, **fields):
        account, customer = (
            ("A-114", self.customer_b) if sender_b else ("A-113", self.customer)
        )
        recipient = "A-113" if sender_b else "A-114"
        counterparty = (
            {**self.payee, "account_id": recipient} if internal else self.payee
        )
        return self.event(
            sid,
            seq,
            "TRANSFER",
            customer=customer,
            account_id=account,
            amount=amount,
            rail="INTERNAL" if internal else "NPSB",
            counterparty=counterparty,
            device_id="D-JUDGE",
            geo="Dhaka",
            **fields,
        )

    def outgoing(self, sid, seq, amount, *, sender_b=False, card=False, **kwargs):
        account, customer = (
            ("A-114", self.customer_b) if sender_b else ("A-113", self.customer)
        )
        fields = (
            {
                "card_id": "CARD-J",
                "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                "entry_mode": "ONLINE",
            }
            if card
            else {"biller_category": "ELECTRICITY"}
        )
        return self.event(
            sid,
            seq,
            "CARD_TXN" if card else "BILL_PAY",
            amount=amount,
            customer=customer,
            account_id=account,
            **fields,
            **kwargs,
        )

    def credit(self, sid, seq, amount, *, sender_b=False, **kwargs):
        account, customer = (
            ("A-114", self.customer_b) if sender_b else ("A-113", self.customer)
        )
        return self.event(
            sid,
            seq,
            "REMITTANCE_IN",
            amount=amount,
            customer=customer,
            account_id=account,
            source_country="GB",
            **kwargs,
        )

    async def send(self, event, expected=ACK, *, status=200, raw=None):
        start = perf_counter()
        if raw is None:
            response = await self.client.post("/decide", json=event)
        else:
            response = await self.client.post(
                "/decide", content=raw, headers={"Content-Type": "application/json"}
            )
        elapsed = perf_counter() - start
        self.latencies.append(elapsed)
        label = f"{self.case}, seq {event.get('seq') if event else '(raw)'}"
        same(response.status_code, status, f"{label} status ({response.text})")
        check_body(response.json(), expected, status, label)
        if elapsed >= 8:
            raise AssertionError(f"{label}: exceeded the grader's 8 s deadline")
        return response.content, elapsed

    async def official(self):
        async def delivery(row, offset=0):
            await asyncio.sleep(offset)
            event = deepcopy(row["event"])
            event["session_id"] += f"-{self.suffix}"
            expected = {k: v for k, v in row["body"].items() if k != "explanation"}
            if "balance_after" in expected:
                expected.setdefault("facts", {})
            await self.send(event, expected, status=row["status"])

        for (wave, _), rows in groupby(
            self.night0, lambda row: (row["wave"], row.get("block"))
        ):
            if wave == "seq":
                for row in rows:
                    await delivery(row)
            else:
                await asyncio.gather(
                    *(delivery(row, index * 0.03) for index, row in enumerate(rows))
                )

    async def races(self):
        for sid in ("race-a", "race-b"):
            await self.send(self.opening(sid))
        a = "race-a"
        seq4 = self.transfer(a, 4, 40)
        future = asyncio.create_task(self.send(seq4, money("APPROVE", 410)))
        await asyncio.sleep(0.035)
        pending_duplicate = asyncio.create_task(self.send(seq4, money("APPROVE", 410)))
        try:
            await self.send(
                self.transfer(a, 2, True), {"error": "INVALID_FIELD"}, status=400
            )
            await self.send(self.transfer("race-b", 2, 30), money("APPROVE", 470))
            if future.done():
                raise AssertionError(
                    "future seq completed before either its predecessors or the gap deadline"
                )
            changed = {**seq4, "amount": 1}
            await self.send(changed, {"error": "PAYLOAD_MISMATCH"}, status=409)
            await self.send(self.transfer(a, 2, 20), money("APPROVE", 480))
            await self.send(self.transfer(a, 3, 30), money("APPROVE", 450))
            first, duplicate = await asyncio.gather(future, pending_duplicate)
            same(duplicate[0], first[0], "pending duplicate bytes")
        finally:
            for task in (future, pending_duplicate):
                if not task.done():
                    task.cancel()
            await asyncio.gather(future, pending_duplicate, return_exceptions=True)

        stamp = (START + timedelta(minutes=1)).isoformat()
        repeated = {
            **seq4,
            "received_at": stamp,
            "unknown": 7,
            "counterparty": {**seq4["counterparty"], "unknown": True},
        }
        response, _ = await self.send(repeated, money("APPROVE", 410))
        same(response, first[0], "canonical duplicate after predecessor recovery")

        later = asyncio.create_task(
            self.send(self.transfer(a, 7, 10), money("APPROVE", 400))
        )
        try:
            await asyncio.sleep(0.05)
            for body in (b'{"bad":', b"[]", b'{"bad":NaN}', b'{"bad":"\xff"}'):
                await self.send(None, {"error": "MALFORMED_JSON"}, status=400, raw=body)
            await self.send(self.transfer("race-b", 3, 10), money("APPROVE", 460))
            if later.done():
                raise AssertionError(
                    "range of missing seqs did not wait for the gap deadline"
                )
            _, elapsed = await later
            if not 1.25 <= elapsed < 4:
                raise AssertionError(
                    f"two consecutive missing seqs should share one 1.5 s gap, got {elapsed:.3f}s"
                )
        finally:
            if not later.done():
                later.cancel()
                await asyncio.gather(later, return_exceptions=True)
        await asyncio.sleep(4)
        for seq in (5, 6):
            late = self.transfer(a, seq, 99)
            await self.send(late, {"error": "STALE_SEQ"}, status=409)
        await self.send(self.transfer(a, 8, 400), money("APPROVE", 0))
        await self.send(
            self.transfer(a, 9, 1), money("DECLINE", 0, "INSUFFICIENT_FUNDS")
        )
        for sid, last in ((a, 10), ("race-b", 4)):
            await self.send(self.event(sid, last, "SESSION_END"))

    async def ledger(self):
        sid = "ledger"
        hold = self.rules(default="HOLD")
        await self.send(self.opening(sid, opening=1000, rules=hold))
        before_midnight = START + timedelta(minutes=49)

        def at(seq):
            return before_midnight + timedelta(minutes=seq - 1)

        async def verdict(seq, ref, choice):
            await self.send(
                self.event(
                    sid,
                    seq,
                    "ANALYST_VERDICT",
                    ref_seq=ref,
                    verdict=choice,
                    moment=at(seq),
                )
            )

        original = self.transfer(sid, 2, 300, internal=True, moment=at(2))
        reserved, _ = await self.send(original, money("HOLD", 700))
        await verdict(3, 2, "LEGIT")
        await self.send(
            self.transfer(sid, 4, 100, internal=True, moment=at(4)), money("HOLD", 600)
        )
        await verdict(5, 4, "FRAUD")
        await self.send(
            self.transfer(sid, 6, 200, internal=True, moment=at(6)),
            money("APPROVE", 500, "HOLD_CAPACITY_EXCEEDED"),
        )
        await verdict(7, 4, "FRAUD")
        await self.send(
            self.outgoing(sid, 8, 700, sender_b=True, moment=at(8)),
            money("APPROVE", 0, "HOLD_CAPACITY_EXCEEDED"),
        )
        await self.send(
            self.event(
                sid, 9, "RULES_UPDATE", rules=self.rules("freeze-amount"), moment=at(9)
            )
        )
        await self.send(
            self.outgoing(sid, 10, 100, moment=at(10)),
            money("DECLINE", 500, "MULE_ACTIVITY", ("freeze-amount",), freeze="A-113"),
        )
        await self.send(
            self.outgoing(sid, 11, 600, moment=at(11)),
            money("DECLINE", 500, "ACCOUNT_FROZEN"),
        )
        await self.send(self.credit(sid, 12, 10, moment=at(12)), money("APPROVE", 510))
        await self.send(self.event(sid, 13, "RULES_UPDATE", rules=hold, moment=at(13)))
        await self.send(
            self.credit(sid, 14, 100, sender_b=True, moment=at(14)),
            money("APPROVE", 100),
        )
        await self.send(
            self.transfer(sid, 15, 100, sender_b=True, internal=True, moment=at(15)),
            money("HOLD", 0),
        )
        await verdict(16, 15, "LEGIT")
        await self.send(self.credit(sid, 17, 1, moment=at(17)), money("APPROVE", 611))
        await self.send(self.event(sid, 18, "SESSION_END", moment=at(18)))
        repeated, _ = await self.send(original, money("HOLD", 700))
        same(
            repeated,
            reserved,
            "old hold bytes after verdict, rules update, freeze, and session end",
        )

    async def history(self):
        sid = "history"
        await self.send(self.opening(sid, opening=10_000))
        midnight = START + timedelta(hours=1)

        def before(seconds):
            return midnight - timedelta(seconds=seconds)

        await self.send(
            self.transfer(sid, 2, 17, moment=before(601)), money("APPROVE", 9_983)
        )
        await self.send(
            self.transfer(sid, 3, 10_000_000, moment=before(600)),
            money("DECLINE", 9_983, "INSUFFICIENT_FUNDS"),
        )
        await self.send(
            self.transfer(sid, 4, 60, memo="old", moment=before(360)),
            money("APPROVE", 9_923),
        )
        await self.send(
            self.transfer(sid, 5, 50, memo=None, moment=before(120)),
            money("APPROVE", 9_873),
        )
        rules = self.rules("feature-stops", "feature-any", disabled="confirm")
        await self.send(
            self.event(sid, 6, "RULES_UPDATE", rules=rules, moment=before(60))
        )
        facts = {
            "f.out_count_10m": 3,
            "f.card_30m": None,
            "f.last_memo": None,
            "f.out_sum_30m_inc": 10_000_227,
        }
        await self.send(
            self.transfer(sid, 7, 100, moment=midnight),
            money("APPROVE", 9_773, matched=("feature-stops",), facts=facts),
        )
        facts = {**facts, "f.card_30m": 0, "f.out_sum_30m_inc": 10_000_427}
        await self.send(
            self.outgoing(sid, 8, 200, card=True, moment=before(-1)),
            money("APPROVE", 9_573, matched=("feature-stops",), facts=facts),
        )
        rules = self.rules("rail-neq", "rail-not-in", "not-rail", "new-int")
        await self.send(
            self.event(sid, 9, "RULES_UPDATE", rules=rules, moment=before(-2))
        )
        await self.send(
            self.outgoing(sid, 10, 100, card=True, moment=before(-3)),
            money(
                "HOLD",
                9_473,
                "ACCOUNT_TAKEOVER",
                ("not-rail",),
                facts={"counterparty.is_new": None},
            ),
        )
        transfer = {**self.transfer(sid, 11, 100, moment=before(-4)), "rail": "RTGS"}
        await self.send(
            transfer, money("APPROVE", 9_373, facts={"counterparty.is_new": True})
        )
        await self.send(self.event(sid, 12, "SESSION_END", moment=before(-5)))

    async def stress(self, waves):
        sids = ("stress-a", "stress-b")
        opening = 2**34 + 800
        for sid in sids:
            await self.send(self.opening(sid, opening=opening))
            await self.send(self.transfer(sid, 2, 2**34), money("APPROVE", 800))
        balance = dict.fromkeys(sids, 800)
        last = dict.fromkeys(sids, 2)
        randomizer = random.Random(3207)
        for _ in range(waves):
            batch = []
            for sid in sids:
                for _ in range(15):
                    last[sid] += 1
                    seq = last[sid]
                    amount = 1 + (seq * 31) % 79
                    if amount <= balance[sid]:
                        balance[sid] -= amount
                        expected = money("APPROVE", balance[sid])
                    else:
                        expected = money("DECLINE", balance[sid], "INSUFFICIENT_FUNDS")
                    batch.append((self.transfer(sid, seq, amount), expected))
            randomizer.shuffle(batch)

            async def deliver(index, event, expected):
                await asyncio.sleep(index * 0.003)
                return await self.send(event, expected)

            replies = await asyncio.gather(
                *(deliver(index, *test) for index, test in enumerate(batch))
            )
            repeated, _ = await self.send(*batch[0])
            same(repeated, replies[0][0], "byte-identical replay after concurrent wave")
        for sid in sids:
            await self.send(self.event(sid, last[sid] + 1, "SESSION_END"))

    async def fraud_verdict(self):
        sid = "verdict-on-decline"
        await self.send(self.opening(sid, rules=self.rules("freeze-amount")))
        await self.send(
            self.transfer(sid, 2, 100),
            money("DECLINE", 500, "MULE_ACTIVITY", ("freeze-amount",), freeze="A-113"),
        )
        await self.send(
            self.event(sid, 3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD")
        )
        await self.send(self.event(sid, 4, "RULES_UPDATE", rules=self.rules("confirm")))
        await self.send(
            self.transfer(sid, 5, 20, sender_b=True),
            money(
                "HOLD",
                180,
                "MULE_ACTIVITY",
                ("confirm",),
                facts={"counterparty.confirmed_fraud": True},
            ),
        )
        other = {
            **self.transfer(sid, 6, 20, sender_b=True),
            "counterparty": {**self.payee, "account_id": "X-772"},
        }
        await self.send(
            other, money("APPROVE", 160, facts={"counterparty.confirmed_fraud": False})
        )
        await self.send(
            self.event(sid, 7, "ANALYST_VERDICT", ref_seq=5, verdict="FRAUD")
        )
        await self.send(self.credit(sid, 8, 1, sender_b=True), money("APPROVE", 181))
        await self.send(self.event(sid, 9, "SESSION_END"))

    async def live_compiler(self):
        # A fresh threshold makes this rule text different on every normal run.
        threshold = 1_000_000 + int(self.suffix[:8], 16)
        text = (
            f"If both the amount is at least {threshold} Taka and it is not the case that the "
            "memo is missing or null, then hold it as a social engineering scam, and keep checking the rest."
        )
        rules = self.rules()
        rules["rules"].append(
            {"id": "uncached-live", "priority": 1, "enabled": True, "text": text}
        )
        sid = "live-compiler"
        await self.send(self.opening(sid, opening=5 * threshold, rules=rules))
        await self.send(
            self.transfer(sid, 2, threshold, memo=""),
            money(
                "HOLD",
                4 * threshold,
                "SOCIAL_ENGINEERING_SCAM",
                ("uncached-live",),
            ),
        )
        await self.send(
            self.transfer(sid, 3, threshold, memo=None), money("APPROVE", 3 * threshold)
        )
        await self.send(
            self.transfer(sid, 4, threshold - 1, memo="present"),
            money("APPROVE", 2 * threshold + 1),
        )
        await self.send(self.event(sid, 5, "SESSION_END"))

    async def run(self, waves, check_live):
        ready = await self.client.get("/health")
        same(ready.status_code, 200, "health status")
        same(ready.json(), {"status": "ok"}, "health body")
        checks = [
            ("official Night 0", self.official, ()),
            ("gap, isolation, malformed inputs, and byte replay", self.races, ()),
            ("cross-midnight holds, capacity, freeze, and settlement", self.ledger, ()),
            (
                "history windows, stop, disabled rule, and strict operators",
                self.history,
                (),
            ),
            (
                "fraud verdict on a declined transfer and payee scope",
                self.fraud_verdict,
                (),
            ),
            (
                "shuffled dual-session rush, 64-bit balances, and exact replay",
                self.stress,
                (waves,),
            ),
        ]
        if check_live:
            checks.append(("uncached compound compilation", self.live_compiler, ()))
        failures = []
        for self.case, check, arguments in checks:
            offset = len(self.latencies)
            try:
                await check(*arguments)
            except (AssertionError, httpx.HTTPError, ValueError) as error:
                failures.append(self.case)
                print(f"FAIL {self.case}: {error}")
            else:
                latencies = self.latencies[offset:]
                print(
                    f"PASS {self.case}: {len(latencies)} requests, max {max(latencies):.3f}s"
                )
        print(
            f"{len(checks) - len(failures)}/{len(checks)} check groups, {len(self.latencies)} decide responses"
        )
        if not check_live:
            print(
                "Uncached provider check skipped. Enable --live-compiler on a keyed server."
            )
        return bool(failures)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8011")
    parser.add_argument(
        "--waves", type=int, default=5, help="shuffled bursts of 30 events"
    )
    parser.add_argument(
        "--live-compiler", action="store_true", help="exercise uncached rule text"
    )
    args = parser.parse_args()
    if args.waves < 1:
        parser.error("--waves must be 1 or more")
    async with httpx.AsyncClient(base_url=args.base_url, timeout=8.0) as client:
        return await Judge(client).run(args.waves, args.live_compiler)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
