import asyncio
import json
import logging
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256

import httpx

from app.rules.ast import Outcome, Rule, RuleSet, validate_condition
from app.rules.features import FEATURES
from app.rules.local import parse_condition
from app.rules.outcome import QUOTED, parse_outcome
from app.rules.prompt import examples, system_prompt
from app.types import jtype

LOG = logging.getLogger(__name__)
COMPILE_BUDGET = 4.0
COMPILE_CACHE_SIZE = 4096
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/"
DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
NUMBER = re.compile(r"(?<![\w.])-?\d+(?![\w.])")


@dataclass(frozen=True)
class CompiledText:
    when: dict
    then: Outcome
    stop: bool


@dataclass(frozen=True)
class CompileResult:
    ok: bool
    ruleset: RuleSet


def _operands(condition):
    if "fact" in condition:
        yield condition
    elif "not" in condition:
        yield from _operands(condition["not"])
    else:
        for child in condition.get("all", condition.get("any", ())):
            yield from _operands(child)


def crosscheck(text, condition):
    leaves = tuple(_operands(condition))
    operands = [
        item
        for leaf in leaves
        for item in (leaf["value"] if type(leaf["value"]) is list else [leaf["value"]])
    ]
    quotes = [
        (
            match[1].replace(r"\"", '"').replace(r"\\", "\\")
            if match[1] is not None
            else match[2]
        )
        for match in QUOTED.finditer(text)
    ]
    strings = {value for value in operands if jtype(value) == "str"}
    if any(quote not in strings for quote in quotes):
        return "A quoted value was omitted or changed"
    numbers = {int(token) for token in NUMBER.findall(QUOTED.sub(" ", text))}
    integers = {value for value in operands if jtype(value) == "int"}
    if integers - numbers:
        return "An integer operand did not occur in the rule text"
    described_numbers = {
        feature.window
        for leaf in leaves
        if (feature := FEATURES.get(leaf["fact"])) and feature.window is not None
    }
    for leaf in leaves:
        if leaf["fact"].startswith("UNKNOWN:"):
            described_numbers.update(
                int(token) for token in NUMBER.findall(leaf["fact"])
            )
        if leaf["fact"] == "event.customer.age_band":
            described_numbers.update(
                int(token) for token in re.findall(r"\d+", str(leaf["value"]))
            )
        if leaf["fact"] == "f.dev_big_60m":
            described_numbers.add(10000)
        if leaf["fact"] == "f.small_card_10m":
            described_numbers.add(100)
    if numbers - integers - described_numbers:
        return (
            "An unquoted number was neither an operand nor part of a selected feature"
        )
    return None


def _key(text):
    return sha256(text.encode("utf-8", errors="surrogatepass")).digest()


class Compiler:
    def __init__(
        self,
        *,
        client=None,
        gemini=None,
        use_cache=True,
        use_local=True,
        force_fail=False,
    ):
        self.client = client
        self.gemini = gemini
        self.gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        self.model = os.getenv("COMPILER_MODEL", "claude-opus-5-5")
        self.retry_model = os.getenv("COMPILER_RETRY_MODEL", "claude-sonnet-5-5")
        self.limit = asyncio.Semaphore(
            max(1, int(os.getenv("LLM_MAX_CONCURRENCY", "12")))
        )
        self.force_fail = force_fail
        self.use_cache = use_cache
        self.use_local = use_local
        self.inflight = {}
        self.cache = OrderedDict()
        self.prompt = system_prompt()
        if use_cache:
            for row in examples():
                text = row["text"]
                then, stop = parse_outcome(text)
                when = validate_condition(row["expected"]["when"])
                self.cache[_key(text)] = CompiledText(when, then, stop)

    async def compile_ruleset(self, raw, deadline=None):
        loop = asyncio.get_running_loop()
        if deadline is None:
            deadline = loop.time() + COMPILE_BUDGET
        default = Outcome(**raw["default"])
        rules = sorted(
            (r for r in raw["rules"] if r["enabled"]),
            key=lambda rule: (rule["priority"], rule["id"]),
        )

        async def compile_rule(row):
            started = loop.time()
            compiled = None
            try:
                async with asyncio.timeout_at(deadline):
                    compiled = await self.compile_text(row["text"], deadline)
            except TimeoutError:
                pass
            except Exception:
                LOG.exception("unexpected compiler failure id=%r", row["id"])
            LOG.log(
                logging.INFO if compiled else logging.WARNING,
                "rule_compile id=%r ok=%s elapsed_ms=%.1f",
                row["id"],
                compiled is not None,
                (loop.time() - started) * 1000,
            )
            if compiled:
                return Rule(row["id"], compiled.when, compiled.then, compiled.stop)
            return None

        compiled = await asyncio.gather(*(compile_rule(row) for row in rules))
        enabled = tuple(rule for rule in compiled if rule is not None)
        return CompileResult(not rules or bool(enabled), RuleSet(default, enabled))

    async def compile_text(self, text, deadline):
        if self.force_fail:
            return None
        if not self.use_cache:
            return await self._translate(text, deadline)
        key = _key(text)
        if key in self.cache:
            self.cache.move_to_end(key)
            LOG.debug("rule_cache hit")
            return self.cache[key]
        if key not in self.inflight:
            LOG.debug("rule_cache miss")
            self.inflight[key] = asyncio.create_task(
                self._translate_cached(key, text, deadline)
            )
        return await asyncio.shield(self.inflight[key])

    async def _translate_cached(self, key, text, deadline):
        try:
            compiled = await self._translate(text, deadline)
            if compiled:
                self.cache[key] = compiled
                if len(self.cache) > COMPILE_CACHE_SIZE:
                    self.cache.popitem(last=False)
            return compiled
        finally:
            del self.inflight[key]

    async def _translate(self, text, deadline):
        try:
            then, stop = parse_outcome(text)
        except ValueError:
            LOG.warning("rule_outcome_unrecognized")
            return None
        if self.use_local:
            when = parse_condition(text)
            if when is not None:
                LOG.info("rule_translate_ok provider=local")
                return CompiledText(validate_condition(when), then, stop)

        attempts = []
        if self.gemini is not None:
            attempts.append(("gemini", self.gemini_model))
        if self.client is not None:
            attempts.append(("anthropic", self.model))
        if not attempts:
            return None
        cross_provider = len(attempts) == 2
        if not cross_provider:
            provider, model = attempts[0]
            attempts.append(
                (provider, self.retry_model if provider == "anthropic" else model)
            )
        message = text
        candidate = None
        for attempt, (provider, model) in enumerate(attempts):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0 or (attempt and remaining < 1.0):
                break
            # The live Gemini endpoint sometimes completes just after two seconds.
            # Reserve at least a second of the four-second budget for fallback.
            first_budget = 2.7 if cross_provider else 2.6
            budget = min(first_budget if not attempt else 3.0, remaining)
            try:
                async with asyncio.timeout(budget):
                    async with self.limit:
                        output = await self._generate(provider, model, message, budget)
                payload = json.loads(output[output.index("{") : output.rindex("}") + 1])
                when = validate_condition(payload["when"], allow_unknown=bool(attempt))
                candidate = CompiledText(when, then, stop)
                issue = crosscheck(text, when)
                if issue is None:
                    LOG.info(
                        "rule_translate_ok provider=%s attempt=%d",
                        provider,
                        attempt + 1,
                    )
                    return candidate
                message = f"{text}\n\nRetry the exact translation. Validation: {issue}."
            except Exception as exc:
                LOG.warning(
                    "rule_translate_failed provider=%s attempt=%d kind=%s",
                    provider,
                    attempt + 1,
                    type(exc).__name__,
                )
                message = f"{text}\n\nRetry the exact translation. Return a valid condition JSON object."
        if candidate is not None:
            LOG.warning("CROSSCHECK_FAIL after compilation retry")
        return candidate

    async def _generate(self, provider, model, message, budget):
        if provider == "gemini":
            response = await self.gemini.post(
                f"models/{model}:generateContent",
                json={
                    "systemInstruction": {"parts": [{"text": self.prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": message}]}],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "maxOutputTokens": 2000,
                    },
                },
                timeout=budget,
            )
            response.raise_for_status()
            parts = response.json()["candidates"][0]["content"]["parts"]
            return "".join(
                part.get("text", "") for part in parts if not part.get("thought")
            )
        reply = await self.client.with_options(
            timeout=budget, max_retries=0
        ).messages.create(
            model=model,
            max_tokens=2000,
            output_config={"effort": "low"},
            system=self.prompt,
            messages=[{"role": "user", "content": message}],
        )
        return "".join(block.text for block in reply.content if block.type == "text")

    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.client is not None:
            await self.client.close()
        if self.gemini is not None:
            await self.gemini.aclose()


def configured_compiler(*, use_cache=True, use_local=True):
    client = None
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if anthropic_key:
        from anthropic import AsyncAnthropic

        client = AsyncAnthropic(api_key=anthropic_key, max_retries=0)
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini = None
    if gemini_key:
        gemini = httpx.AsyncClient(
            base_url=GEMINI_API, headers={"x-goog-api-key": gemini_key}
        )
    return Compiler(
        client=client,
        gemini=gemini,
        use_cache=use_cache,
        use_local=use_local and os.getenv("COMPILER_LOCAL_RULES", "1") != "0",
        force_fail=os.getenv("COMPILER_FORCE_FAIL") == "1",
    )
