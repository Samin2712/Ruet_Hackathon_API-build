from dataclasses import dataclass

from app.rules.keywords import KEYWORDS
from app.types import jtype

OPS = frozenset(
    {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }
)
SCALARS = frozenset({"null", "str", "int", "bool"})


@dataclass(frozen=True)
class Outcome:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(frozen=True)
class Rule:
    id: str
    when: dict
    then: Outcome
    stop: bool


@dataclass(frozen=True)
class RuleSet:
    default: Outcome
    rules: tuple[Rule, ...] = ()

    @property
    def facts(self):
        return {name for rule in self.rules for name in read_facts(rule.when)}


def read_facts(condition):
    if "fact" in condition:
        yield condition["fact"]
    elif "not" in condition:
        yield from read_facts(condition["not"])
    else:
        children = condition.get("all", condition.get("any", ()))
        for child in children:
            yield from read_facts(child)


def validate_condition(condition, *, allow_unknown=False, depth=1):
    if type(condition) is not dict or depth > 8:
        raise ValueError("Condition must be an object with depth at most eight")
    if condition.keys() in ({"all"}, {"any"}, {"not"}):
        op, content = next(iter(condition.items()))

        def validate(child):
            return validate_condition(
                child, allow_unknown=allow_unknown, depth=depth + 1
            )

        if op == "not":
            return {"not": validate(content)}
        if type(content) is not list:
            raise ValueError(f"{op} requires an array")
        return {op: [validate(child) for child in content]}

    if condition.keys() not in ({"fact", "op"}, {"fact", "op", "value"}):
        raise ValueError("Leaf must contain fact, op and value")
    fact, op = condition["fact"], condition["op"]
    if type(fact) is not str or not fact:
        raise ValueError("Expected a fact name")
    if fact not in KEYWORDS and not fact.startswith("UNKNOWN:"):
        if not allow_unknown:
            raise ValueError("Use a keyword or prefix an undefined fact with UNKNOWN:")
        fact = f"UNKNOWN:{fact}"
    if type(op) is not str or op not in OPS:
        raise ValueError("Unknown operator")
    if op != "is_missing" and "value" not in condition:
        raise ValueError("Leaf must contain a value")
    value = condition.get("value")
    if op == "is_missing":
        value = None
    elif op in ("gt", "gte", "lt", "lte") and jtype(value) != "int":
        raise ValueError(f"{op} requires an integer")
    elif op in ("in", "not_in", "contains_any"):
        permitted = {"str"} if op == "contains_any" else SCALARS
        if type(value) is not list or any(
            jtype(item) not in permitted for item in value
        ):
            raise ValueError(f"Invalid {op} operand")
    elif op in ("eq", "neq") and jtype(value) not in SCALARS:
        raise ValueError(f"{op} requires a scalar")
    return {"fact": fact, "op": op, "value": value}
