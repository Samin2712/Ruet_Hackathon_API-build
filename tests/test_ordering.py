import asyncio
from pathlib import Path
import json

import httpx

from app.main import app

NIGHT = json.loads(
    (
        Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"
    ).read_text(encoding="utf-8")
)["deliveries"]


def test_pending_duplicate_compilation_and_gap(monkeypatch):
    async def run():
        async with app.router.lifespan_context(app):
            entered = asyncio.Event()
            release = asyncio.Event()
            store = app.state.sessions
            real_compile = store.compiler.compile_ruleset

            async def blocked(rules, deadline):
                if rules["version"] == "R-2":
                    entered.set()
                    await release.wait()
                return await real_compile(rules, deadline)

            monkeypatch.setattr(store.compiler, "compile_ruleset", blocked)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                start = NIGHT[0]["event"]
                assert (await client.post("/decide", json=start)).status_code == 200
                for delivery in NIGHT[1:4]:
                    assert (
                        await client.post("/decide", json=delivery["event"])
                    ).status_code == 200
                update = NIGHT[4]["event"]
                first = asyncio.create_task(client.post("/decide", json=update))
                await asyncio.wait_for(entered.wait(), 1)
                duplicate = asyncio.create_task(client.post("/decide", json=update))
                await asyncio.sleep(0)
                assert not first.done() and not duplicate.done()
                clash = await client.post(
                    "/decide",
                    json={
                        **update,
                        "rules": {**update["rules"], "version": "different"},
                    },
                )
                assert (
                    clash.status_code == 409
                    and clash.json()["error"] == "PAYLOAD_MISMATCH"
                )
                other = {**start, "session_id": "other"}
                assert (
                    await asyncio.wait_for(client.post("/decide", json=other), 0.5)
                ).status_code == 200
                release.set()
                a, b = await asyncio.gather(first, duplicate)
                assert a.content == b.content and a.status_code == b.status_code == 200
                result = await client.post("/decide", json=NIGHT[5]["event"])
                assert result.json()["balance_after"] == 65000

                short = {
                    **start,
                    "session_id": "large-gap",
                    "config": {**start["config"], "gap_timeout_ms": 10},
                }
                assert (await client.post("/decide", json=short)).status_code == 200
                distant_end = {
                    **NIGHT[-1]["event"],
                    "session_id": "large-gap",
                    "seq": 10**9,
                }
                assert (
                    await asyncio.wait_for(
                        client.post("/decide", json=distant_end), 0.5
                    )
                ).status_code == 200
                late = {**NIGHT[1]["event"], "session_id": "large-gap"}
                response = await client.post("/decide", json=late)
                assert (
                    response.status_code == 409
                    and response.json()["error"] == "STALE_SEQ"
                )

    asyncio.run(run())
