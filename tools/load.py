"""Check exact balances and latency during independent 30-request rushes."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
from random import Random
import sys
from time import perf_counter
from uuid import uuid4

import httpx

from replay import differences

SAMPLE = (
    Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"
)
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


async def run(base_url, nights, parallel_rushes):
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))["deliveries"]
    source = sample[0]["event"]
    transfer = sample[5]["event"]
    timestamp = datetime.fromisoformat(source["ts"])
    config = {
        **source["config"],
        "accounts": [
            {
                "account_id": transfer["account_id"],
                "customer_id": transfer["customer"]["id"],
                "balance": 10000,
            }
        ],
        "rules": {
            "version": "baseline",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }
    elapsed = []
    errors = []
    rushes = asyncio.Semaphore(parallel_rushes)
    async with AsyncExitStack() as stack:
        pools = []
        for _ in range(nights):
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=base_url,
                    timeout=8,
                    trust_env=False,
                    limits=httpx.Limits(
                        max_connections=30,
                        max_keepalive_connections=30,
                        keepalive_expiry=25,
                    ),
                )
            )
            pools.append(client)

        async def night(index, client):
            session_id = f"load-{uuid4().hex}"

            async def send(seq, kind, data, expected, wait=0):
                if wait:
                    await asyncio.sleep(wait)
                at = (timestamp + timedelta(seconds=seq - 1)).isoformat()
                event = {
                    **data,
                    "session_id": session_id,
                    "seq": seq,
                    "type": kind,
                    "ts": at,
                    "received_at": at,
                }
                start = perf_counter()
                try:
                    response = await client.post("/decide", json=event)
                    duration = perf_counter() - start
                    elapsed.append(duration)
                    issues = differences({"status": 200, "body": expected}, response)
                    if duration > 3:
                        issues.append(f"latency {duration:.3f}s exceeds 3 s")
                except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                    issues = [str(exc)]
                errors.extend(f"night {index} seq {seq}: {issue}" for issue in issues)

            async def pay(seq, wait=0):
                await send(
                    seq,
                    "TRANSFER",
                    {**transfer, "amount": 100},
                    {
                        **ACK,
                        "decision": "APPROVE",
                        "balance_after": 10000 - (seq - 1) * 100,
                    },
                    wait,
                )

            await send(1, "SESSION_START", {"config": config}, ACK)
            for seq in range(2, 10):
                await pay(seq)
            order = list(range(10, 40))
            Random(index).shuffle(order)
            async with rushes:
                await asyncio.gather(
                    *(pay(seq, index * 0.002) for index, seq in enumerate(order))
                )
            await send(40, "SESSION_END", {}, ACK)

        await asyncio.gather(
            *(night(index, client) for index, client in enumerate(pools))
        )

    for error in errors:
        print(error, file=sys.stderr)
    print(
        f"{nights} nights, up to {parallel_rushes} overlapping 30-request waves, {len(elapsed)}/{nights * 40} responses, "
        f"max {max(elapsed, default=0):.3f}s, {len(errors)} failures"
    )
    return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--nights", type=int, default=10)
    parser.add_argument(
        "--parallel-rushes",
        type=int,
        default=1,
        help="overlapping 30-request waves (default matches the contest wave size)",
    )
    args = parser.parse_args()
    if args.nights < 1:
        parser.error("--nights must be positive")
    if args.parallel_rushes < 1:
        parser.error("--parallel-rushes must be positive")
    raise SystemExit(asyncio.run(run(args.base_url, args.nights, args.parallel_rushes)))
