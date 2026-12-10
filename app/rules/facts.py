from app.rules.features import FEATURES, MONEY_OUT, compute_feature
from app.rules.keywords import BUILTINS, EVENT_FIELDS
from app.timeutil import calendar_date
from app.types import field, strict_eq


class FactContext:
    def __init__(self, session, event, balance):
        self.session = session
        self.event = event
        self.balance = balance
        self.values = {}

    def resolve(self, name):
        if name not in self.values:
            self.values[name] = self._resolve(name)
        return self.values[name]

    def collect(self, ruleset):
        return {
            name: self.resolve(name)
            for name in sorted(ruleset.facts)
            if name in BUILTINS or name in FEATURES
        }

    def _resolve(self, name):
        event = self.event
        if name in EVENT_FIELDS:
            return field(event.data, name.removeprefix("event."))
        if name in FEATURES:
            return compute_feature(
                FEATURES[name], event.data, event.at, self.session.history
            )
        if name in BUILTINS and event.kind in MONEY_OUT:
            return self._builtin(name)
        return None

    def _builtin(self, name):
        event = self.event
        data = event.data
        if name == "account.balance":
            return self.balance
        if name == "txn.hour":
            return event.at.hour
        if name == "txn.geo_is_home":
            return (
                strict_eq(data["geo"], data["customer"]["home_geo"])
                if "geo" in data
                else None
            )
        if name == "txn.amount_pct_of_monthly_avg":
            return data["amount"] * 100 // max(1, data["customer"]["avg_monthly_out"])
        if event.kind != "TRANSFER":
            return None
        counterparty = data["counterparty"]
        if name == "counterparty.is_new":
            return counterparty["first_seen"] is None
        if name == "counterparty.first_seen_days":
            first_seen = counterparty["first_seen"]
            return (
                (event.at.date() - calendar_date(first_seen)).days
                if first_seen is not None
                else None
            )
        payee = counterparty["account_id"]
        if name == "counterparty.confirmed_fraud":
            return payee in self.session.confirmed_fraud
        for at, past in reversed(self.session.history):
            if (
                past["type"] == "BENEFICIARY_ADD"
                and strict_eq(past["customer"]["id"], data["customer"]["id"])
                and strict_eq(past["beneficiary"]["account_id"], payee)
            ):
                return int((event.at - at).total_seconds() // 60)
        return None
