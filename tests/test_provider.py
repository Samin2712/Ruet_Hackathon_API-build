import asyncio
import json

import httpx2
from anthropic import AsyncAnthropic

from app.rules.compiler import Compiler

RULE = (
    "If the amount is at least 6241 Taka, decline it as mule activity and freeze "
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
