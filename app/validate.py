from dataclasses import dataclass
from datetime import datetime
import json

from app.rules.features import MONEY
from app.rules.keywords import DECISIONS, REASONS
from app.timeutil import calendar_date, timestamp
from app.types import jtype, strict_eq


class InvalidEvent(ValueError):
    pass


def _integer(value, minimum=None):
    if jtype(value) != "int" or (minimum is not None and value < minimum):
        raise ValueError("invalid integer")


def _enum(*options):
    def check(value):
        if not any(strict_eq(value, option) for option in options):
            raise ValueError("invalid enum")

    return check


def _kind(kind):
    def check(value):
        if jtype(value) != kind:
            raise ValueError("invalid field type")

    return check


def _date(value):
    if value is not None:
        calendar_date(value)


def _memo(value):
    if value is not None:
        STRING(value)


def _array(schema):
    def check(values):
        if jtype(values) != "list":
            raise ValueError("expected array")
        return [_project(value, schema) for value in values]

    return check


def _project(source, schema):
    if jtype(source) != "obj":
        raise InvalidEvent("INVALID_FIELD")
    projected = {}
    for key, check in schema.items():
        if key == "memo" and key not in source:
            continue
        if key not in source or (
            source[key] is None and key not in {"first_seen", "memo"}
        ):
            raise InvalidEvent("MISSING_FIELD")
        value = source[key]
        try:
            if isinstance(check, dict):
                projected[key] = _project(value, check)
            else:
                result = check(value)
                projected[key] = value if result is None else result
        except InvalidEvent:
            raise
        except (ValueError, OverflowError):
            raise InvalidEvent("INVALID_FIELD") from None
    return projected


STRING, BOOL = _kind("str"), _kind("bool")


def _nonnegative(value):
    _integer(value, 0)


def _positive(value):
    _integer(value, 1)


def _check_timestamp(value):
    timestamp(value)


CUSTOMER = {
    "id": STRING,
    "segment": _enum(
        "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"
    ),
    "age_band": _enum("18-25", "26-35", "36-45", "46-59", "60+"),
    "account_age_days": _nonnegative,
    "last_active_days": _nonnegative,
    "avg_monthly_out": _nonnegative,
    "home_geo": STRING,
}
PAYEE = {"account_id": STRING, "bank": STRING, "name": STRING}
ACCOUNT = {"account_id": STRING, "customer_id": STRING, "balance": _integer}
RULE = {"id": STRING, "priority": _integer, "enabled": BOOL, "text": STRING}
RULESET = {
    "version": STRING,
    "default": {"decision": _enum(*DECISIONS), "reason": _enum(*REASONS)},
    "rules": _array(RULE),
}
CONFIG = {
    "night_start": _check_timestamp,
    "night_end": _check_timestamp,
    "hold_capacity_per_hour": _nonnegative,
    "gap_timeout_ms": _nonnegative,
    "accounts": _array(ACCOUNT),
    "rules": RULESET,
}
MONEY_FIELDS = {"customer": CUSTOMER, "account_id": STRING, "amount": _positive}
EVENT_SCHEMAS = {
    "ANALYST_VERDICT": {"ref_seq": _integer, "verdict": _enum("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": PAYEE},
    "BILL_PAY": {**MONEY_FIELDS, "biller_category": STRING},
    "CARD_TXN": {
        **MONEY_FIELDS,
        "card_id": STRING,
        "merchant": {"id": STRING, "category": STRING, "country": STRING},
        "entry_mode": _enum("ONLINE", "POS"),
    },
    "DEVICE_CHANGE": {
        "customer": CUSTOMER,
        "old_device_id": STRING,
        "new_device_id": STRING,
    },
    "LOGIN": {
        "customer": CUSTOMER,
        "device_id": STRING,
        "geo": STRING,
        "success": BOOL,
    },
    "MFS_CASHOUT": {**MONEY_FIELDS, "agent_id": STRING, "geo": STRING, "memo": _memo},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": STRING, "method": STRING},
    "REMITTANCE_IN": {**MONEY_FIELDS, "source_country": STRING},
    "RULES_UPDATE": {"rules": RULESET},
    "SALARY_CREDIT": {**MONEY_FIELDS, "source": STRING},
    "SESSION_END": {},
    "SESSION_START": {"config": CONFIG},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {
        **MONEY_FIELDS,
        "rail": _enum("NPSB", "BEFTN", "RTGS", "INTERNAL"),
        "device_id": STRING,
        "geo": STRING,
        "counterparty": {**PAYEE, "first_seen": _date},
        "memo": _memo,
    },
}


@dataclass(frozen=True)
class Event:
    data: dict
    at: datetime
    key: str

    @property
    def seq(self):
        return self.data["seq"]

    @property
    def kind(self):
        return self.data["type"]

    @property
    def session_id(self):
        return self.data["session_id"]


def _invalid_constant(value):
    raise ValueError(value)


def parse_event(body):
    try:
        raw = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise InvalidEvent("MALFORMED_JSON") from None
    if jtype(raw) != "obj":
        raise InvalidEvent("MALFORMED_JSON")

    envelope = _project(
        raw,
        {
            "session_id": STRING,
            "seq": _positive,
            "ts": timestamp,
            "received_at": timestamp,
        },
    )
    kind = raw.get("type")
    if kind is None:
        raise InvalidEvent("MISSING_FIELD")
    if jtype(kind) != "str" or kind not in EVENT_SCHEMAS:
        raise InvalidEvent("UNKNOWN_TYPE")
    at = envelope["ts"]
    if envelope.pop("received_at") < at:
        raise InvalidEvent("INVALID_FIELD")
    if strict_eq(kind, "SESSION_START") and not strict_eq(envelope["seq"], 1):
        raise InvalidEvent("INVALID_FIELD")
    envelope["ts"] = raw["ts"]
    data = {**envelope, "type": kind, **_project(raw, EVENT_SCHEMAS[kind])}
    key = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return Event(data, at, key)


def internal_recipient(event):
    if strict_eq(event.data.get("rail"), "INTERNAL"):
        return event.data["counterparty"]["account_id"]
    return None


def validate_accounts(event, accounts):
    if event.kind not in MONEY:
        return
    source = event.data["account_id"]
    recipient = internal_recipient(event)
    if source not in accounts or (recipient is not None and recipient not in accounts):
        raise InvalidEvent("UNKNOWN_ACCOUNT")
    if not strict_eq(accounts[source].customer_id, event.data["customer"]["id"]):
        raise InvalidEvent("INVALID_FIELD")
    if strict_eq(recipient, source):
        raise InvalidEvent("INVALID_FIELD")
