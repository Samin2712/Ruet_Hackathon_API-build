"""Replay a Night Watch delivery file over HTTP."""

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import glob
from itertools import groupby
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.types import strict_eq

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def differences(delivery, response):
    if response.status_code != delivery["status"]:
        return [
            f"HTTP {response.status_code}, expected {delivery['status']}: {response.text}"
        ]
    actual = response.json()
    expected = delivery["body"]
    keys = ("error",) if delivery["status"] != 200 else GRADED
    diffs = [
        f"{key}: {actual.get(key)!r}, expected {expected.get(key)!r}"
        for key in keys
        if not strict_eq(actual.get(key), expected.get(key))
    ]
    if delivery["status"] == 200:
        actual_facts = actual.get("facts", {})
        expected_facts = expected.get("facts", {})
        for key, value in expected_facts.items():
            if key not in actual_facts or not strict_eq(actual_facts[key], value):
                diffs.append(
                    f"facts.{key}: {actual_facts.get(key)!r}, expected {value!r}"
                )
        extra = actual_facts.keys() - expected_facts.keys()
        if extra:
            try:
                from app.rules.keywords import KEYWORDS
            except ImportError:
                KEYWORDS = set()
            for key in sorted(extra):
                if key in KEYWORDS or key.startswith("event."):
                    diffs.append(f"unexpected facts.{key}")
                else:
                    print(f"  warning: undefined fact {key}")
        if expected.get("balance_after") is not None and not isinstance(
            actual.get("explanation"), str
        ):
            diffs.append("missing money-event explanation")
    return diffs


async def replay(client, path):
    source = json.loads(Path(path).read_text(encoding="utf-8"))
    suffix = uuid4().hex
    counts = Counter()
    results = {}
    wire = {}

    async def send(index, delivery, stagger=0):
        if delivery.get("drop"):
            return
        await asyncio.sleep(delivery.get("delay_ms", 0) / 1000 + stagger)
        event = deepcopy(delivery.get("event"))
        if isinstance(event, dict) and isinstance(event.get("session_id"), str):
            event["session_id"] += "-" + suffix
        start = time.perf_counter()
        label = event.get("seq", "raw") if isinstance(event, dict) else "raw"
        try:
            if "raw_body" in delivery:
                response = await client.post(
                    "/decide", content=delivery["raw_body"].encode()
                )
            else:
                response = await client.post("/decide", json=event)
            wire[index] = response.status_code, response.content
            diffs = differences(delivery, response)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            diffs = [str(exc)]
        elapsed = time.perf_counter() - start
        if elapsed > 7:
            diffs.append("greater than 7 s")
        if elapsed * 1000 < delivery.get("min_elapsed_ms", 0):
            diffs.append(f"returned before {delivery['min_elapsed_ms']} ms")
        results[index] = delivery, label, elapsed, diffs

    print(path)
    for (wave, _), group in groupby(
        enumerate(source["deliveries"], 1),
        key=lambda item: (item[1].get("wave", "seq"), item[1].get("block")),
    ):
        if wave == "seq":
            for index, delivery in group:
                await send(index, delivery)
        else:
            await asyncio.gather(
                *(
                    send(index, delivery, min(position * 0.003, 0.1))
                    for position, (index, delivery) in enumerate(group)
                )
            )
    for index, (delivery, label, elapsed, diffs) in sorted(results.items()):
        reference = delivery.get("same_as")
        if reference is not None and (
            index not in wire or wire[index] != wire.get(reference)
        ):
            diffs.append(f"response differs from delivery {reference}")
        status = "FAIL" if diffs else "PASS"
        counts[delivery.get("tag", "untagged"), status] += 1
        print(f"  {status} delivery {index} seq {label} ({elapsed:.3f}s)")
        for diff in diffs:
            print(f"    {diff}")
    for tag in sorted({tag for tag, _ in counts}):
        print(f"  {tag}: {counts[tag, 'PASS']} passed, {counts[tag, 'FAIL']} failed")
    return sum(count for (_, status), count in counts.items() if status == "FAIL")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    paths = [
        path
        for pattern in args.paths
        for path in (sorted(glob.glob(pattern)) or [pattern])
    ]
    async with httpx.AsyncClient(base_url=args.base_url, timeout=8) as client:
        return bool(sum([await replay(client, path) for path in paths]))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
