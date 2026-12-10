import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.rules.compiler import Compiler
from app.rules.local import parse_condition
from app.rules.prompt import examples

OUTCOME = ", then hold it as a social engineering scam, and keep checking the rest."


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        (
            "the amount is at least 81937 Taka",
            {"fact": "event.amount", "op": "gte", "value": 81937},
        ),
        (
            "the amount is no more than 913",
            {"fact": "event.amount", "op": "lte", "value": 913},
        ),
        (
            "the transfer payee is a confirmed fraudster",
            {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
        ),
        (
            "the transfer rail is something other than beftn",
            {"fact": "event.rail", "op": "neq", "value": "BEFTN"},
        ),
        (
            'the memo contains any of these, ignoring case: "Decline it", "Keep   spaces", "ঢাকা"',
            {
                "fact": "event.memo",
                "op": "contains_any",
                "value": ["Decline it", "Keep   spaces", "ঢাকা"],
            },
        ),
        (
            "the number of failed logins by this customer in the 30 minutes before this event is at least 17",
            {
                "fact": "f.failed_logins_30m",
                "op": "gte",
                "value": 17,
            },
        ),
        (
            "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
            "from the same account in the 10 minutes before this one is more than 19",
            {
                "fact": "f.out_count_10m",
                "op": "gt",
                "value": 19,
            },
        ),
    ],
)
def test_local_unfamiliar_literals(phrase, expected):
    assert parse_condition(f"If {phrase}{OUTCOME}") == expected


@pytest.mark.parametrize(
    "phrase",
    [
        "the number of failed logins by this customer in the 50 minutes before this event is at least 2",
        "both the amount is at least 100 and the customer took an international flight",
        "the amount is more than 5 or the amount is less than 2",
        'the memo contains any of these, ignoring case: "valid",',
        'the amount is equal to the string "100"',
    ],
)
def test_local_declines_incomplete_or_unknown_phrases(phrase):
    assert parse_condition(f"If {phrase}{OUTCOME}") is None


def test_local_never_drops_a_condition_in_the_action_suffix():
    text = "If the amount is more than 20, hold it as mule activity only when the payee is new, and keep checking the rest."
    assert parse_condition(text) is None


def test_recognized_golden_conditions_match_exactly():
    parsed = [
        (when, row)
        for row in examples()
        if (when := parse_condition(row["text"])) is not None
    ]
    assert len(parsed) >= 10
    for when, row in parsed:
        assert when == row["expected"]["when"], row["note"]


def test_local_nested_rule_compiles_without_a_provider():
    async def run():
        text = (
            "If both the amount is at least 3141592 Taka and it is not the case "
            f"that the memo is missing or null{OUTCOME}"
        )
        compiler = Compiler(use_cache=False)
        try:
            result = await compiler.compile_text(
                text, asyncio.get_running_loop().time() + 4
            )
            assert result.then.decision == "HOLD"
            assert result.then.reason == "SOCIAL_ENGINEERING_SCAM"
            assert result.when == {
                "all": [
                    {"fact": "event.amount", "op": "gte", "value": 3141592},
                    {"not": {"fact": "event.memo", "op": "is_missing", "value": None}},
                ]
            }
        finally:
            await compiler.close()

    asyncio.run(run())


def test_fresh_rules_update_applies_without_provider_keys(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("COMPILER_LOCAL_RULES", "1")
    monkeypatch.setenv("COMPILER_FORCE_FAIL", "0")
    fixture_path = (
        Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"
    )
    events = [
        row["event"]
        for row in json.loads(fixture_path.read_text(encoding="utf-8"))["deliveries"]
    ]
    start = next(event for event in events if event["type"] == "SESSION_START")
    transfer = next(event for event in events if event["type"] == "TRANSFER")
    at = datetime.fromisoformat(start["ts"])
    session_id = "local-only-rules-update"
    rules = {
        "version": "start",
        "rules": [],
        "default": {"decision": "APPROVE", "reason": "NONE"},
    }

    def envelope(seq, event_type):
        timestamp = (at + timedelta(seconds=seq - 1)).isoformat()
        return {
            "session_id": session_id,
            "seq": seq,
            "type": event_type,
            "ts": timestamp,
            "received_at": timestamp,
        }

    with TestClient(app) as client:
        assert (
            client.post(
                "/decide",
                json={
                    **envelope(1, "SESSION_START"),
                    "config": {**start["config"], "rules": rules},
                },
            ).status_code
            == 200
        )
        update = {
            **rules,
            "version": "local-update",
            "rules": [
                {
                    "id": "new-exact-rule",
                    "priority": 1,
                    "enabled": True,
                    "text": "If both the amount is at least 8310 Taka and it is not the case "
                    f"that the memo is missing or null{OUTCOME}",
                }
            ],
        }
        assert (
            client.post(
                "/decide", json={**envelope(2, "RULES_UPDATE"), "rules": update}
            ).status_code
            == 200
        )
        held = client.post(
            "/decide",
            json={
                **transfer,
                **envelope(3, "TRANSFER"),
                "amount": 8310,
                "memo": "",
            },
        ).json()
        assert (held["decision"], held["matched_rules"], held["balance_after"]) == (
            "HOLD",
            ["new-exact-rule"],
            71690,
        )
        approved = client.post(
            "/decide",
            json={
                **transfer,
                **envelope(4, "TRANSFER"),
                "amount": 8310,
                "memo": None,
            },
        ).json()
        assert (
            approved["decision"],
            approved["matched_rules"],
            approved["balance_after"],
        ) == (
            "APPROVE",
            [],
            63380,
        )
