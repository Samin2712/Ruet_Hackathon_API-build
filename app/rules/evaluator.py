from dataclasses import dataclass
import operator
import unicodedata

from app.rules.ast import SCALARS
from app.types import jtype, strict_eq

NUMERIC = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
COMBINE_STRATEGIES = {"first_match", "severity", "severity_reasons_of_winner"}


def _normalized(value):
    return unicodedata.normalize("NFC", value).lower()


def leaf_matches(fact, op, value):
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    kind = jtype(fact)
    if op in ("eq", "neq"):
        if kind != jtype(value) or kind not in SCALARS:
            return False
        equal = strict_eq(fact, value)
        return equal if op == "eq" else not equal
    if op in NUMERIC:
        return kind == jtype(value) == "int" and NUMERIC[op](fact, value)
    if op in ("in", "not_in"):
        if kind not in SCALARS or jtype(value) != "list":
            return False
        contains = any(strict_eq(fact, item) for item in value)
        return contains if op == "in" else not contains
    if op == "contains_any":
        if kind != "str" or jtype(value) != "list":
            return False
        text = _normalized(fact)
        return any(_normalized(item) in text for item in value if jtype(item) == "str")
    return False


def matches(condition, resolve):
    if "all" in condition:
        return all(matches(child, resolve) for child in condition["all"])
    if "any" in condition:
        return any(matches(child, resolve) for child in condition["any"])
    if "not" in condition:
        return not matches(condition["not"], resolve)
    return leaf_matches(resolve(condition["fact"]), condition["op"], condition["value"])


@dataclass(frozen=True)
class Evaluation:
    decision: str
    reasons: tuple[str, ...]
    matched: tuple[str, ...] = ()
    freeze: bool = False


def default_evaluation(ruleset):
    return Evaluation(ruleset.default.decision, (ruleset.default.reason,))


def evaluate(ruleset, resolve, strategy="severity"):
    matched = []
    for rule in ruleset.rules:
        if matches(rule.when, resolve):
            matched.append(rule)
            if rule.stop:
                break
    if not matched:
        return default_evaluation(ruleset)
    decision = (
        matched[0].then.decision
        if strategy == "first_match"
        else max((r.then.decision for r in matched), key=SEVERITY.__getitem__)
    )
    reasons = tuple(
        dict.fromkeys(
            rule.then.reason
            for rule in matched
            if strategy != "severity_reasons_of_winner"
            or rule.then.decision == decision
        )
    )
    return Evaluation(
        decision,
        tuple(reason for reason in reasons if reason != "NONE") or ("NONE",),
        tuple(rule.id for rule in matched),
        any(rule.then.decision == "DECLINE" and rule.then.freeze for rule in matched),
    )
