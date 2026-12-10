"""Parse an exact subset of the desk's condition language."""

import json
import re

from app.rules.keywords import KEYWORDS
from app.rules.outcome import QUOTED, REASON_TEXT

_REASON = "|".join(phrase for phrase in REASON_TEXT if phrase != "no fraud reason")
_OUTCOME = re.compile(
    r"(?:approve|hold|decline)(?: it)?(?: for (?:the )?analysts)? "
    r"(?:as (?:an? )?(?:" + _REASON + r")|with no fraud reason)"
    r"(?:,?(?: and)? freeze the account)?"
    r"(?:,? and|,)? (?:don['’]t check any further rules|"
    r"do not check any further rules|keep checking the rest)\.?",
    re.IGNORECASE,
)
_OUTCOME_START = re.compile(
    r"(?:,\s*(?:then\s+)?|\s+then\s+)(?=approve\b|hold\b|decline\b)", re.I
)
_NUMBER = r"([0-9]{1,18})"
_BOUNDARIES = {
    "at least": "gte",
    "more than": "gt",
    "no more than": "lte",
    "at most": "lte",
    "less than": "lt",
    "equal to": "eq",
}
_NUMERIC = (
    (r"the amount", "event.amount"),
    (r"the available balance before this event", "account.balance"),
    (r"the dhaka clock hour", "txn.hour"),
    (
        r"the number of failed logins by this customer in the ([0-9]{1,3}) minutes before this event",
        "f.failed_logins_{}m",
    ),
    (
        r"the number of outgoing payments \(transfers, mfs cash-outs, card payments or bill payments\) "
        r"from the same account in the ([0-9]{1,3}) minutes before this (?:event|one)",
        "f.out_count_{}m",
    ),
)
_BOOLEAN = {
    "the transfer payee is new": ("counterparty.is_new", True),
    "the transfer payee is a confirmed fraudster": (
        "counterparty.confirmed_fraud",
        True,
    ),
    "the customer is elderly": ("event.customer.segment", "ELDERLY"),
    "this event is an mfs cash-out": ("event.type", "MFS_CASHOUT"),
}
_GROUPS = {
    "both ": ("and", "all"),
    "either ": ("or", "any"),
}
_MEMO_PREFIX = re.compile(r"the memo contains any of these, ignoring case:\s*", re.I)
_RAIL = re.compile(
    r"the transfer rail is( something other than)? (RTGS|NPSB|BEFTN|INTERNAL)", re.I
)
_OPERATORS = "|".join(_BOUNDARIES)
_NEGATION = "it is not the case that "


def _mask_quotes(text):
    return QUOTED.sub(lambda hit: "\0" * len(hit[0]), text)


def _leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def _numeric(text):
    for phrase, keyword in _NUMERIC:
        if match := re.fullmatch(
            rf"{phrase} is (?:(?P<op>{_OPERATORS}) )?{_NUMBER}(?: taka)?", text, re.I
        ):
            if match[0].lower().endswith(" taka") and keyword != "event.amount":
                return None
            fact = keyword.format(match[1]) if "{}" in keyword else keyword
            if fact not in KEYWORDS:
                return None
            return _leaf(
                fact,
                _BOUNDARIES.get((match["op"] or "").lower(), "eq"),
                int(match.groups()[-1]),
            )
    return None


def _memo_list(text):
    values = []
    remaining = text.strip()
    if not remaining:
        return None
    while remaining:
        match = QUOTED.match(remaining)
        if match is None:
            return None
        values.append(json.loads(match[0]) if match[1] is not None else match[2])
        remaining = remaining[match.end() :].strip()
        if not remaining:
            return _leaf("event.memo", "contains_any", values)
        if not remaining.startswith(","):
            return None
        remaining = remaining[1:].strip()
    return None


def _condition(text, depth=1):
    if depth > 7:
        return None
    text = text.strip()
    lower = text.lower()
    if lower in _BOOLEAN:
        fact, value = _BOOLEAN[lower]
        return _leaf(fact, "eq", value)
    if lower == "the memo is missing or null":
        return _leaf("event.memo", "is_missing")
    if rail := _RAIL.fullmatch(text):
        return _leaf("event.rail", "neq" if rail[1] else "eq", rail[2].upper())
    if memo := _MEMO_PREFIX.match(text):
        return _memo_list(text[memo.end() :])
    if numeric := _numeric(text):
        return numeric
    if lower.startswith(_NEGATION):
        child = _condition(text[len(_NEGATION) :], depth + 1)
        return {"not": child} if child is not None else None
    for prefix, (separator, op) in _GROUPS.items():
        if not lower.startswith(prefix):
            continue
        body = text[len(prefix) :]
        splits = list(re.finditer(rf"\s+{separator}\s+", _mask_quotes(body), re.I))
        # Multiple candidate splits could have different meanings. Let the model
        # handle those instead of guessing at scope.
        if len(splits) != 1:
            return None
        split = splits[0]
        left = _condition(body[: split.start()], depth + 1)
        right = _condition(body[split.end() :], depth + 1)
        if left is not None and right is not None:
            return {op: [left, right]}
    return None


def parse_condition(text):
    """Return a complete condition AST or decline unrecognized wording."""
    if len(text) > 4096:
        return None
    text = text.strip()
    if not text.lower().startswith("if "):
        return None
    for marker in _OUTCOME_START.finditer(_mask_quotes(text)):
        if _OUTCOME.fullmatch(text[marker.end() :]):
            try:
                return _condition(text[3 : marker.start()])
            except ValueError:
                return None
    return None
