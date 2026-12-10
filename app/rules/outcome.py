import re

from app.rules.ast import Outcome

QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|“([^”]*)”')
REASON_TEXT = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "no fraud reason": "NONE",
}
VERBS = {
    "approve": "APPROVE",
    "approved": "APPROVE",
    "hold": "HOLD",
    "held": "HOLD",
    "decline": "DECLINE",
    "declined": "DECLINE",
}
STOP = re.compile(r"\b(?:don't|do not) check any further rules\b")
CONTINUE = re.compile(r"\bkeep checking the rest\b")
OUTCOME_REASON = re.compile(
    r"\b(?:as\s+(?:an?\s+)?(?P<reason>"
    + "|".join(phrase for phrase in REASON_TEXT if phrase != "no fraud reason")
    + r")|with\s+(?P<none>no fraud reason))\b"
)


def parse_outcome(text):
    unquoted = QUOTED.sub(" ", text).lower().replace("’", "'")
    decisions = {
        VERBS[verb]
        for verb in re.findall(
            r"\b(approve|approved|hold|held|decline|declined)\b", unquoted
        )
    }
    reasons = {
        REASON_TEXT[match["reason"] or match["none"]]
        for match in OUTCOME_REASON.finditer(unquoted)
    }
    stop = bool(STOP.search(unquoted))
    keep_going = bool(CONTINUE.search(unquoted))
    if len(decisions) != 1 or len(reasons) != 1 or stop == keep_going:
        raise ValueError(
            "Could not determine one decision, reason and stop instruction"
        )
    decision = decisions.pop()
    return (
        Outcome(
            decision,
            reasons.pop(),
            decision == "DECLINE" and "freeze the account" in unquoted,
        ),
        stop,
    )
