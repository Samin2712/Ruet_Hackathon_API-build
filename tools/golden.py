"""Measure uncached rule translation accuracy and latency against hand-written ASTs."""

import argparse
import asyncio
from math import ceil
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.rules.compiler import COMPILE_BUDGET, configured_compiler
from app.rules.prompt import examples, in_prompt


def normalized(condition):
    if "not" in condition:
        return "not", normalized(condition["not"])
    for op in ("all", "any"):
        if op in condition:
            return op, tuple(sorted(map(normalized, condition[op]), key=repr))
    name = condition["fact"]
    if name.startswith("UNKNOWN:"):
        name = "UNKNOWN:"
    return "leaf", name, condition["op"], repr(condition["value"])


async def benchmark(burst):
    rows = examples()
    compiler = configured_compiler(use_cache=False, use_local=False)
    loop = asyncio.get_running_loop()

    async def measure(row):
        start = perf_counter()
        compiled = await compiler.compile_text(
            row["text"], loop.time() + COMPILE_BUDGET
        )
        elapsed = perf_counter() - start
        expected = row["expected"]
        ok = compiled is not None and (
            normalized(compiled.when) == normalized(expected["when"])
            and compiled.then.decision == expected["then"]["decision"]
            and compiled.then.reason == expected["then"]["reason"]
            and compiled.then.freeze is expected["then"]["freeze"]
            and compiled.stop is expected["stop"]
        )
        print(f"{'PASS' if ok else 'FAIL'} {row['note']} {elapsed:.3f}s")
        if not ok:
            print(f"  expected {expected}; received {compiled}")
        return ok, elapsed

    async def measure_ruleset(batch):
        raw = {
            "version": "golden",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": str(index),
                    "priority": index,
                    "enabled": True,
                    "text": row["text"],
                }
                for index, row in enumerate(batch)
            ],
        }
        start = perf_counter()
        result = await compiler.compile_ruleset(raw)
        return perf_counter() - start, len(result.ruleset.rules) == len(batch)

    try:
        results = []
        # Keep the full concurrency on the final burst without counting repeated rows in accuracy.
        for offset in range(0, len(rows), burst):
            batch = rows[offset : offset + burst]
            padding = [rows[index % len(rows)] for index in range(burst - len(batch))]
            results.extend(
                await asyncio.gather(*(measure(row) for row in batch + padding))
            )
        rulesets = [
            await measure_ruleset(rows[offset : offset + 5])
            for offset in range(0, len(rows) - 4, 5)
        ]
    finally:
        await compiler.close()

    timings = sorted(elapsed for _, elapsed in results)
    accurate = [ok for ok, _ in results[: len(rows)]]
    official = [
        ok for ok, row in zip(accurate, rows) if row["note"].startswith("night0-")
    ]
    paraphrases = [
        ok for ok, row in zip(accurate, rows) if not row["note"].startswith("night0-")
    ]
    held_out = [ok for ok, row in zip(accurate, rows) if not in_prompt(row["note"])]
    p99 = timings[ceil(len(timings) * 0.99) - 1]
    max_group = max(elapsed for elapsed, _ in rulesets)
    print(
        f"Official {sum(official)}/{len(official)}; paraphrases {sum(paraphrases)}/{len(paraphrases)}"
    )
    print(f"Paraphrases excluded from compiler prompt: {sum(held_out)}/{len(held_out)}")
    print(
        f"Rule timings, burst {burst}: p50={median(timings):.3f}s p99={p99:.3f}s max={max(timings):.3f}s"
    )
    print(
        f"Five-rule ruleset max={max_group:.3f}s; fully compiled {sum(ok for _, ok in rulesets)}/{len(rulesets)}"
    )
    return not (
        all(official)
        and sum(paraphrases) / len(paraphrases) >= 0.95
        and p99 <= 2.5
        and max_group < 3.5
        and all(ok for _, ok in rulesets)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--burst", type=int, default=12)
    args = parser.parse_args()
    if not any(
        os.getenv(key, "").strip() for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY")
    ):
        parser.error(
            "GEMINI_API_KEY or ANTHROPIC_API_KEY is required for the uncached benchmark"
        )
    if args.burst < 1:
        parser.error("--burst must be positive")
    raise SystemExit(asyncio.run(benchmark(args.burst)))
