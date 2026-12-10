from dataclasses import dataclass

from app.types import field, jtype, strict_eq

MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY = MONEY_OUT | MONEY_IN


@dataclass(frozen=True)
class Feature:
    aggregate: str
    types: frozenset[str]
    key: str
    window: int | None = None
    value: str = "amount"
    include_current: bool = False
    filter: str = ""

    def describe(self):
        filters = {
            "failed": "success equals false",
            "successful": "success equals true",
            "large": "amount at least 10000",
            "small": "amount no more than 100",
            "new": "counterparty.first_seen is missing or null",
        }
        result = (
            f"{self.aggregate} of {self.value}"
            if self.aggregate in {"sum", "max", "distinct", "latest"}
            else self.aggregate
        )
        return (
            f"{result} across {', '.join(sorted(self.types))}; same {self.key}; "
            + (
                f"inclusive previous {self.window} minutes; "
                if self.window
                else "entire night; "
            )
            + (
                "includes current if eligible"
                if self.include_current
                else "earlier events only"
            )
            + (f"; filter {filters[self.filter]}" if self.filter else "")
        )


def spec(aggregate, types, key, window=None, **options):
    return Feature(aggregate, frozenset(types.split()), key, window, **options)


FEATURES = {
    "agents_90m": spec(
        "distinct",
        "MFS_CASHOUT",
        "account_id",
        90,
        value="agent_id",
        include_current=True,
    ),
    "bills_20m": spec("count", "BILL_PAY", "account_id", 20),
    "card_30m": spec("count", "CARD_TXN", "card_id", 30),
    "card_cnt_5m": spec("count", "CARD_TXN", "card_id", 5),
    "card_count_10m": spec("count", "CARD_TXN", "card_id", 10),
    "card_max_120m": spec("max", "CARD_TXN", "card_id", 120, include_current=True),
    "card_max_30m": spec("max", "CARD_TXN", "card_id", 30),
    "card_txn_15m": spec("count", "CARD_TXN", "card_id", 15),
    "cash_count_60m": spec("count", "MFS_CASHOUT", "customer.id", 60),
    "cash_max_45m": spec("max", "MFS_CASHOUT", "account_id", 45),
    "cashouts_10m": spec("count", "MFS_CASHOUT", "account_id", 10),
    "cp_senders_30m": spec(
        "distinct",
        "TRANSFER",
        "counterparty.account_id",
        30,
        value="account_id",
        include_current=True,
    ),
    "cust_amt_60m": spec("sum", "TRANSFER LOGIN", "customer.id", 60),
    "dev_big_60m": spec(
        "count", "TRANSFER MFS_CASHOUT", "device_id", 60, filter="large"
    ),
    "dev_fail_30m": spec("count", "LOGIN", "device_id", 30, filter="failed"),
    "dev_people_60m": spec(
        "distinct", "LOGIN TRANSFER", "device_id", 60, value="customer.id"
    ),
    "devices_60m": spec("distinct", "LOGIN", "customer.id", 60, value="device_id"),
    "failed_25m": spec("count", "LOGIN", "customer.id", 25, filter="failed"),
    "last_memo": spec("latest", "TRANSFER", "account_id", value="memo"),
    "last_out_memo": spec("latest", "TRANSFER MFS_CASHOUT", "account_id", value="memo"),
    "last_reset_method": spec(
        "latest", "PASSWORD_RESET", "customer.id", value="method"
    ),
    "mins_since_device_change": spec("mins_since", "DEVICE_CHANGE", "customer.id"),
    "mins_since_fail": spec("mins_since", "LOGIN", "customer.id", filter="failed"),
    "mins_since_login": spec("mins_since", "LOGIN", "customer.id", filter="successful"),
    "mins_since_out": Feature("mins_since", MONEY_OUT, "account_id"),
    "mins_since_reset": spec("mins_since", "PASSWORD_RESET", "customer.id"),
    "mins_since_sim_swap": spec("mins_since", "SIM_SWAP", "customer.id"),
    "new_device": spec("latest", "DEVICE_CHANGE", "customer.id", value="new_device_id"),
    "out_cnt_60m": Feature("count", MONEY_OUT, "account_id", 60),
    "out_new_sum_90m": spec("sum", "TRANSFER", "account_id", 90, filter="new"),
    "out_sum_30m_inc": Feature(
        "sum", MONEY_OUT, "account_id", 30, include_current=True
    ),
    "payers_60m": spec(
        "distinct", "TRANSFER", "counterparty.account_id", 60, value="account_id"
    ),
    "senders_15m": spec(
        "distinct",
        "TRANSFER",
        "counterparty.account_id",
        15,
        value="account_id",
        include_current=True,
    ),
    "senders_to_cp_60m": spec(
        "distinct",
        "TRANSFER",
        "counterparty.account_id",
        60,
        value="account_id",
        include_current=True,
    ),
    "small_card_10m": spec("count", "CARD_TXN", "card_id", 10, filter="small"),
    "tr_max_60m": spec("max", "TRANSFER", "account_id", 60),
}
FEATURES.update(
    {
        f"failed_logins_{minutes}m": spec(
            "count", "LOGIN", "customer.id", minutes, filter="failed"
        )
        for minutes in (20, 30, 45, 60)
    }
)
FEATURES.update(
    {
        f"out_count_{minutes}m": Feature("count", MONEY_OUT, "account_id", minutes)
        for minutes in (10, 15, 20, 25, 30)
    }
)
FEATURES.update(
    {
        f"out_sum_{minutes}m": Feature("sum", MONEY_OUT, "account_id", minutes)
        for minutes in (15, 30, 60, 90)
    }
)
FEATURES = {f"f.{name}": feature for name, feature in FEATURES.items()}


def _passes_filter(name, event):
    if name in ("failed", "successful"):
        return strict_eq(event.get("success"), name == "successful")
    if name in ("large", "small"):
        amount = event.get("amount")
        return jtype(amount) == "int" and (
            amount >= 10000 if name == "large" else amount <= 100
        )
    if name == "new":
        return field(event, "counterparty.first_seen") is None
    return True


def compute_feature(feature, event, timestamp, history):
    key = field(event, feature.key)
    if key is None:
        return None
    window_seconds = feature.window * 60 if feature.window is not None else None

    def candidates():
        if feature.include_current:
            yield timestamp, event
        yield from reversed(history)

    def matching():
        for past_time, past in candidates():
            if (
                window_seconds is not None
                and (timestamp - past_time).total_seconds() > window_seconds
            ):
                # History is in seq order, and the mission guarantees timestamps rise with seq.
                break
            if (
                past_time <= timestamp
                and past["type"] in feature.types
                and strict_eq(field(past, feature.key), key)
                and _passes_filter(feature.filter, past)
            ):
                yield past_time, past

    rows = matching()
    if feature.aggregate == "count":
        return sum(1 for _ in rows)
    if feature.aggregate in ("latest", "mins_since"):
        latest = next(rows, None)
        if latest is None:
            return None
        return (
            field(latest[1], feature.value)
            if feature.aggregate == "latest"
            else int((timestamp - latest[0]).total_seconds() // 60)
        )
    values = (field(past, feature.value) for _, past in rows)
    if feature.aggregate == "distinct":
        return len({(jtype(value), value) for value in values if value is not None})
    numbers = (value for value in values if jtype(value) == "int")
    return sum(numbers) if feature.aggregate == "sum" else max(numbers, default=None)
