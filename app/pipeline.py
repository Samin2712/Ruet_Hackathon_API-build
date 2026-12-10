from dataclasses import replace
import logging
import os

from app.explain import explain
from app.response import ACK, reply
from app.rules.evaluator import (
    COMBINE_STRATEGIES,
    Evaluation,
    default_evaluation,
    evaluate,
)
from app.rules.facts import FactContext
from app.rules.features import MONEY, MONEY_IN
from app.types import strict_eq
from app.validate import internal_recipient

LOG = logging.getLogger(__name__)


class Pipeline:
    def __init__(self):
        self.strategy = os.getenv("COMBINE_STRATEGY", "severity")
        if self.strategy not in COMBINE_STRATEGIES:
            raise ValueError("Unsupported COMBINE_STRATEGY")

    def __call__(self, session, event):
        if event.kind == "ANALYST_VERDICT":
            self._verdict(session, event)
        if event.kind in MONEY:
            return self._money(session, event)
        return ACK

    def _money(self, session, event):
        ledger = session.ledger
        account_id = event.data["account_id"]
        amount = event.data["amount"]
        account = ledger.accounts[account_id]

        if event.kind in MONEY_IN:
            result = _response(
                Evaluation("APPROVE", ("NONE",)), account.available + amount
            )
            ledger.credit(account_id, amount)
            return result
        if account.frozen:
            return _response(
                Evaluation("DECLINE", ("ACCOUNT_FROZEN",)), account.available
            )
        if account.available < amount:
            return _response(
                Evaluation("DECLINE", ("INSUFFICIENT_FUNDS",)), account.available
            )

        context = FactContext(session, event, account.available)
        try:
            facts = context.collect(session.rules)
            result = evaluate(session.rules, context.resolve, self.strategy)
        except Exception:
            LOG.exception("rule evaluation failed seq=%s", event.seq)
            facts = {}
            result = default_evaluation(session.rules)

        hour = (event.at.date(), event.at.hour)
        if result.decision == "HOLD":
            if session.hold_count[hour] >= session.hold_capacity:
                result = replace(
                    result, decision="APPROVE", reasons=("HOLD_CAPACITY_EXCEEDED",)
                )

        freeze = result.decision == "DECLINE" and result.freeze
        available = (
            account.available - amount
            if result.decision != "DECLINE"
            else account.available
        )
        response = _response(result, available, facts, account_id if freeze else None)
        receiver = internal_recipient(event)
        if freeze:
            account.frozen = True
        if result.decision == "APPROVE":
            ledger.debit(account_id, amount, receiver)
        elif result.decision == "HOLD":
            session.hold_count[hour] += 1
            ledger.reserve(event.seq, account_id, amount, receiver)
        return response

    @staticmethod
    def _verdict(session, event):
        ref = event.data["ref_seq"]
        legitimate = strict_eq(event.data["verdict"], "LEGIT")
        session.ledger.resolve(ref, legitimate)
        previous = session.processed.get(ref)
        if not legitimate and previous is not None and previous["type"] == "TRANSFER":
            session.confirmed_fraud.add(previous["counterparty"]["account_id"])


def _response(result, available, facts=None, frozen_account=None):
    body = {
        "decision": result.decision,
        "reason_codes": list(result.reasons),
        "matched_rules": list(result.matched),
        "actions": (
            []
            if frozen_account is None
            else [{"type": "FREEZE", "account_id": frozen_account}]
        ),
        "balance_after": available,
        "explanation": explain(result.decision, result.reasons, result.matched, facts),
    }
    if facts is not None:
        body["facts"] = facts
    return reply(200, body)
