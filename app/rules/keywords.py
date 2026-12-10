from app.rules.features import FEATURES

EVENT_FIELDS = frozenset(
    "event." + name
    for name in """
type amount account_id customer.id customer.segment customer.age_band
customer.account_age_days customer.last_active_days customer.avg_monthly_out
customer.home_geo geo device_id rail memo counterparty.account_id counterparty.bank
counterparty.name counterparty.first_seen agent_id card_id merchant.id
merchant.category merchant.country entry_mode biller_category source source_country
success old_device_id new_device_id method beneficiary.account_id beneficiary.bank
beneficiary.name ref_seq verdict
""".split()
)

BUILTINS = {
    "account.balance": "available balance before this event",
    "txn.hour": "event hour on the Dhaka clock, from 0 to 23",
    "txn.geo_is_home": "whether event.geo exactly equals customer.home_geo",
    "txn.amount_pct_of_monthly_avg": "floor of amount times 100 divided by max(1, customer.avg_monthly_out)",
    "counterparty.is_new": "transfer payee has never been paid before (first_seen is null)",
    "counterparty.first_seen_days": "days from transfer payee first_seen date to the event's Dhaka date",
    "counterparty.confirmed_fraud": "whether an earlier FRAUD verdict named a transfer to this payee",
    "counterparty.mins_since_beneficiary_add": "whole minutes since this customer last added this transfer payee",
}

KEYWORDS = EVENT_FIELDS | BUILTINS.keys() | FEATURES.keys()
REASONS = frozenset(
    {
        "NONE",
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
    }
)
DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
