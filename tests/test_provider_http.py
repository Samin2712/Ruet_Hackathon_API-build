"""Exercise the deployed entry point and the SDK through real loopback HTTP."""

import asyncio
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
RULE = (
    "If the amount is at least 12345 taka, hold it as mule activity, "
    "and keep checking the rest."
)
OUTAGE_RULE = RULE.replace("12345", "23456")
SLOW_RULE = RULE.replace("12345", "34567")


@contextmanager
def provider_simulation():
    calls = Counter()
    entered = Event()
    release = Event()

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/messages"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            instruction = body["messages"][0]["content"].split("\n\n", 1)[0]
            calls[instruction] += 1
            status = 200
            if instruction == RULE and calls[instruction] == 1:
                entered.set()
                release.wait(5)
                status = 429
            elif instruction == OUTAGE_RULE:
                status = 503
            elif instruction == SLOW_RULE:
                time.sleep(5)
            assert instruction in (RULE, OUTAGE_RULE, SLOW_RULE)
            if status == 200:
                condition = {"fact": "event.amount", "op": "gte", "value": 12345}
                payload = {
                    "id": "msg_local",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": [
                        {"type": "text", "text": json.dumps({"when": condition})}
                    ],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            else:
                error_type = "rate_limit_error" if status == 429 else "api_error"
                payload = {
                    "type": "error",
                    "error": {"type": error_type, "message": "fixture"},
                }
            wire = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(wire)))
                self.end_headers()
                self.wfile.write(wire)
            except (BrokenPipeError, ConnectionResetError):
                # The timeout case intentionally closes the upstream connection.
                pass

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls, entered, release
        finally:
            release.set()
            server.shutdown()
            worker.join(timeout=2)


@contextmanager
def night_watch(upstream, log_path):
    env = {
        **os.environ,
        "ANTHROPIC_API_KEY": "local-fixture-key",
        "GEMINI_API_KEY": "",
        "COMPILER_LOCAL_RULES": "0",
        "ANTHROPIC_BASE_URL": upstream,
        "COMPILER_FORCE_FAIL": "0",
        "COMBINE_STRATEGY": "severity",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--workers",
                "1",
                "--no-access-log",
            ],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while process.poll() is None and time.monotonic() < deadline:
                output = log_path.read_text(encoding="utf-8", errors="replace")
                match = re.search(
                    r"Uvicorn running on (http://127\.0\.0\.1:\d+)", output
                )
                if match:
                    yield match[1]
                    return
                time.sleep(0.05)
            raise AssertionError(log_path.read_text(encoding="utf-8", errors="replace"))
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)


def test_provider_errors_through_http(tmp_path):
    fixture = json.loads(
        (ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text(encoding="utf-8")
    )["deliveries"]
    original_start = next(
        row["event"] for row in fixture if row["event"]["type"] == "SESSION_START"
    )
    transfer = next(
        row["event"] for row in fixture if row["event"]["type"] == "TRANSFER"
    )
    origin = datetime.fromisoformat(original_start["ts"])

    def rules(text=None):
        return {
            "version": "provider-http",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": (
                []
                if text is None
                else [
                    {
                        "id": "provider-rule",
                        "priority": 1,
                        "enabled": True,
                        "text": text,
                    }
                ]
            ),
        }

    def event(seq, kind, session_id="provider-a", **body):
        at = (origin + timedelta(seconds=seq - 1)).isoformat()
        return {
            "session_id": session_id,
            "seq": seq,
            "type": kind,
            "ts": at,
            "received_at": at,
            **body,
        }

    def start(session_id):
        return event(
            1,
            "SESSION_START",
            session_id,
            config={**original_start["config"], "rules": rules()},
        )

    async def exercise(base, entered, release):
        async with httpx.AsyncClient(
            base_url=base, timeout=8, trust_env=False
        ) as client:

            async def post(message):
                return await client.post("/decide", json=message)

            async def pay(
                seq, amount, balance, session_id="provider-a", decision="HOLD"
            ):
                fields = {
                    name: transfer[name]
                    for name in (
                        "customer",
                        "account_id",
                        "rail",
                        "device_id",
                        "geo",
                        "counterparty",
                    )
                }
                response = await post(
                    event(seq, "TRANSFER", session_id, **fields, amount=amount)
                )
                assert response.status_code == 200, response.text
                assert response.json()["decision"] == decision
                assert response.json()["balance_after"] == balance

            assert (await post(start("provider-a"))).status_code == 200
            msg = event(2, "RULES_UPDATE", rules=rules(RULE))
            updating = asyncio.create_task(post(msg))
            duplicate = None
            try:
                assert await asyncio.to_thread(
                    entered.wait, 3
                ), "SDK never reached local provider"
                duplicate = asyncio.create_task(post(dict(msg)))
                assert (await client.get("/health")).json() == {"status": "ok"}
                assert (await post(start("provider-b"))).status_code == 200
                await pay(2, 500, 79500, session_id="provider-b", decision="APPROVE")
                assert not updating.done()
            finally:
                release.set()
            first, second = await asyncio.gather(updating, duplicate)
            assert first.status_code == second.status_code == 200
            assert first.content == second.content
            await pay(3, 12345, 67655)

            failed = event(4, "RULES_UPDATE", rules=rules(OUTAGE_RULE))
            error = await post(failed)
            repeated = await post(failed)
            assert error.status_code == repeated.status_code == 422
            assert error.json() == {"error": "COMPILATION_FAILED"}
            assert error.content == repeated.content
            await pay(5, 23456, 44199)

            start_time = time.monotonic()
            slow = await post(event(6, "RULES_UPDATE", rules=rules(SLOW_RULE)))
            assert 2 < time.monotonic() - start_time < 7.5
            assert slow.status_code == 422 and slow.json() == {
                "error": "COMPILATION_FAILED"
            }
            await pay(7, 12345, 31854)

    with provider_simulation() as (upstream, calls, entered, release):
        with night_watch(upstream, tmp_path / "night-watch.log") as base:
            asyncio.run(exercise(base, entered, release))
        assert calls == {RULE: 2, OUTAGE_RULE: 2, SLOW_RULE: 2}
