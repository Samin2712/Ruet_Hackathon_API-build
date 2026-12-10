import asyncio
import json

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic

from app.rules.compiler import GEMINI_API, Compiler

RULE = (
    "If this event's amount is at least 6241 Taka, decline it as mule activity and freeze "
    "the account, and don't check any further rules."
)


def test_sdk_retry_single_flight_and_partial_ruleset():
    async def run():
        sent = []

        async def transport(request):
            body = json.loads(request.content)
            sent.append(body)
            assert RULE in body["messages"][0]["content"]
            assert body["output_config"] == {"effort": "low"}
            when = {
                "fact": "event.amount",
                "op": "gte",
                "value": 9999 if len(sent) == 1 else 6241,
            }
            return httpx2.Response(
                200,
                json={
                    "id": "msg_fixture",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": [{"type": "text", "text": json.dumps({"when": when})}],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
            )

        account = AsyncAnthropic(
            api_key="fixture-key",
            http_client=httpx2.AsyncClient(
                transport=httpx2.MockTransport(transport),
            ),
        )
        compiler = Compiler(client=account)
        try:
            deadline = asyncio.get_running_loop().time() + 4
            left, right = await asyncio.gather(
                compiler.compile_text(RULE, deadline),
                compiler.compile_text(RULE, deadline),
            )
            assert left is right
            assert left.when == {"fact": "event.amount", "op": "gte", "value": 6241}
            assert left.then.freeze and left.stop and left.then.decision == "DECLINE"
            assert [request["model"] for request in sent] == [
                compiler.model,
                compiler.retry_model,
            ]
            base = {
                "version": "test",
                "default": {"decision": "APPROVE", "reason": "NONE"},
            }
            good = {"id": "good", "text": RULE, "priority": 2, "enabled": True}
            bad = {**good, "id": "bad", "text": "Broken outcome", "priority": 1}
            reduced = await compiler.compile_ruleset({**base, "rules": [good, bad]})
            assert reduced.ok and [rule.id for rule in reduced.ruleset.rules] == [
                "good"
            ]
            failed = await compiler.compile_ruleset({**base, "rules": [bad]})
            assert not failed.ok and failed.ruleset.rules == ()
            assert len(sent) == 2
        finally:
            await compiler.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "gemini_result",
    ["gemini_only", "success", "slow_success", 400, 429, "bad_ast", "timeout"],
)
def test_gemini_preference_and_anthropic_failover(gemini_result):
    async def run():
        calls = []
        condition = {"fact": "event.amount", "op": "gte", "value": 6241}

        async def google(request):
            calls.append("gemini")
            assert request.url.host == "generativelanguage.googleapis.com"
            assert request.url.path.endswith(":generateContent")
            assert not request.url.query
            assert request.headers["x-goog-api-key"] == "fixture-gemini"
            body = json.loads(request.content)
            assert body["generationConfig"]["responseMimeType"] == "application/json"
            assert body["contents"] == [{"role": "user", "parts": [{"text": RULE}]}]
            if isinstance(gemini_result, int):
                return httpx.Response(
                    gemini_result, json={"error": {"message": "fixture"}}
                )
            if gemini_result == "slow_success":
                await asyncio.sleep(2.1)
            if gemini_result == "timeout":
                await asyncio.sleep(60)
                pytest.fail("Gemini must be cancelled before the compiler deadline")
            when = (
                {**condition, "value": "6241"}
                if gemini_result == "bad_ast"
                else condition
            )
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": json.dumps({"when": when})},
                                ]
                            }
                        }
                    ]
                },
            )

        async def anthropic(request):
            calls.append("anthropic")
            body = json.loads(request.content)
            assert body["messages"][0]["content"].startswith(RULE)
            return httpx2.Response(
                200,
                json={
                    "id": "msg_fallback",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "content": [
                        {"type": "text", "text": json.dumps({"when": condition})}
                    ],
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
            )

        gemini = httpx.AsyncClient(
            base_url=GEMINI_API,
            headers={"x-goog-api-key": "fixture-gemini"},
            transport=httpx.MockTransport(google),
        )
        fallback = None
        if gemini_result != "gemini_only":
            fallback = AsyncAnthropic(
                api_key="fixture-anthropic",
                http_client=httpx2.AsyncClient(
                    transport=httpx2.MockTransport(anthropic)
                ),
            )
        compiler = Compiler(client=fallback, gemini=gemini)
        try:
            deadline = asyncio.get_running_loop().time() + 4
            result = await compiler.compile_text(RULE, deadline)
            assert result.when == condition
            assert result.then.decision == "DECLINE" and result.then.freeze
            assert calls == (
                ["gemini"]
                if gemini_result in ("success", "gemini_only", "slow_success")
                else ["gemini", "anthropic"]
            )
            assert await compiler.compile_text(RULE, deadline) is result
        finally:
            await compiler.close()

    asyncio.run(run())
