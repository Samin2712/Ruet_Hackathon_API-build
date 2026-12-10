from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.rules.facts import FactContext
from app.rules.features import FEATURES, compute_feature

AT = datetime.fromisoformat("2026-12-11T00:00:00+06:00")
CUSTOMER = {"id": "U", "avg_monthly_out": 0, "home_geo": "Dhaka"}
OTHER = {"id": "V", "avg_monthly_out": 1, "home_geo": "Rajshahi"}


def event(kind, **fields):
    return {"type": kind, "customer": CUSTOMER, "account_id": "A", **fields}


def ago(minutes, kind, **fields):
    return AT - timedelta(minutes=minutes), event(kind, **fields)


PAYEE = {"account_id": "C", "first_seen": None}
TRANSFER = event(
    "TRANSFER", amount=100, counterparty=PAYEE, geo="Dhaka", device_id="D1"
)
CARD = event("CARD_TXN", amount=700, card_id="CARD")
CASH = event("MFS_CASHOUT", amount=100, agent_id="G3")
HISTORY = [
    ago(40, "LOGIN", device_id="D3", success=False),
    ago(30, "DEVICE_CHANGE", new_device_id="D-NEW"),
    ago(20, "LOGIN", device_id="D1", success=False),
    ago(16, "SIM_SWAP"),
    ago(15, "MFS_CASHOUT", amount=300, agent_id="G1", memo="earlier"),
    ago(
        12,
        "TRANSFER",
        amount=12000,
        counterparty=PAYEE,
        device_id="D1",
        memo="transfer",
    ),
    ago(11, "PASSWORD_RESET", method="CALL"),
    ago(8, "CARD_TXN", amount=500, card_id="CARD"),
    ago(
        6,
        "TRANSFER",
        amount=30,
        counterparty=PAYEE,
        device_id="D1",
        account_id="B",
        customer=OTHER,
    ),
    ago(5, "BILL_PAY", amount=200),
    ago(4.5, "LOGIN", device_id="D2", success=True),
    ago(4, "MFS_CASHOUT", amount=400, agent_id="G2", memo=None),
    ago(3, "CARD_TXN", amount=55, card_id="CARD"),
    ago(2, "LOGIN", device_id="D1", success=False),
]
ON_TRANSFER = {
    "bills_20m": (1, 0),
    "cash_count_60m": (2, 0),
    "cash_max_45m": (400, None),
    "cashouts_10m": (1, 0),
    "cp_senders_30m": (2, 0),
    "cust_amt_60m": (12000, 0),
    "dev_big_60m": (1, 0),
    "dev_fail_30m": (2, 0),
    "dev_people_60m": (2, 0),
    "devices_60m": (3, 0),
    "failed_25m": (2, 0),
    "failed_logins_20m": (2, 0),
    "failed_logins_30m": (2, 0),
    "failed_logins_45m": (3, 0),
    "failed_logins_60m": (3, 0),
    "last_memo": ("transfer", None),
    "last_out_memo": (None, None),
    "last_reset_method": ("CALL", None),
    "mins_since_device_change": (30, None),
    "mins_since_fail": (2, None),
    "mins_since_login": (4, None),
    "mins_since_out": (3, None),
    "mins_since_reset": (11, None),
    "mins_since_sim_swap": (16, None),
    "new_device": ("D-NEW", None),
    "out_cnt_60m": (6, 0),
    "out_count_10m": (4, 0),
    "out_count_15m": (6, 0),
    "out_count_20m": (6, 0),
    "out_count_25m": (6, 0),
    "out_count_30m": (6, 0),
    "out_new_sum_90m": (12000, 0),
    "out_sum_30m_inc": (13555, 0),
    "out_sum_15m": (13455, 0),
    "out_sum_30m": (13455, 0),
    "out_sum_60m": (13455, 0),
    "out_sum_90m": (13455, 0),
    "payers_60m": (2, 0),
    "senders_15m": (2, 0),
    "senders_to_cp_60m": (2, 0),
    "tr_max_60m": (12000, None),
}
ON_CARD = {
    "card_30m": (2, 0),
    "card_cnt_5m": (1, 0),
    "card_count_10m": (2, 0),
    "card_max_120m": (700, None),
    "card_max_30m": (500, None),
    "card_txn_15m": (2, 0),
    "small_card_10m": (1, 0),
}
ON_CASH = {"agents_90m": (3, 0)}


def test_all_documented_features_are_in_fixture():
    assert FEATURES.keys() == {
        "f." + name for table in (ON_TRANSFER, ON_CARD, ON_CASH) for name in table
    }


CASES = [
    (name, current, positive, empty)
    for current, table in ((TRANSFER, ON_TRANSFER), (CARD, ON_CARD), (CASH, ON_CASH))
    for name, (positive, empty) in table.items()
]


@pytest.mark.parametrize(
    ("name", "current", "positive", "empty"), CASES, ids=[case[0] for case in CASES]
)
def test_features(name, current, positive, empty):
    spec = FEATURES["f." + name]
    assert compute_feature(spec, current, AT, HISTORY) == positive
    assert compute_feature(spec, {**current, "type": "SIM_SWAP"}, AT, []) == empty
    assert compute_feature(spec, {"type": current["type"]}, AT, HISTORY) is None


def test_builtin_facts_across_dhaka_midnight():
    data = {**TRANSFER, "counterparty": {"account_id": "C", "first_seen": "2026-12-10"}}
    session = SimpleNamespace(
        history=HISTORY
        + [ago(1.5, "BENEFICIARY_ADD", beneficiary={"account_id": "C"})],
        confirmed_fraud={"C"},
    )
    context = FactContext(
        session, SimpleNamespace(data=data, kind="TRANSFER", at=AT), 244
    )
    expected = {
        "account.balance": 244,
        "txn.hour": 0,
        "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 10000,
        "counterparty.is_new": False,
        "counterparty.first_seen_days": 1,
        "counterparty.confirmed_fraud": True,
        "counterparty.mins_since_beneficiary_add": 1,
    }
    assert {name: context.resolve(name) for name in expected} == expected
    context = FactContext(
        session, SimpleNamespace(data=CARD, kind="CARD_TXN", at=AT), 244
    )
    assert context.resolve("txn.geo_is_home") is None
    assert context.resolve("counterparty.confirmed_fraud") is None
    assert context.resolve("f.card_count_11m") is None
    assert context.resolve("event.ts") is None
