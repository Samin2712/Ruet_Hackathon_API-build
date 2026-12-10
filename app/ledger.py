from dataclasses import dataclass


@dataclass
class Account:
    customer_id: str
    available: int
    frozen: bool = False


@dataclass(frozen=True)
class Hold:
    account_id: str
    amount: int
    receiver: str | None


class Ledger:
    def __init__(self, accounts):
        self.accounts = {
            row["account_id"]: Account(row["customer_id"], row["balance"])
            for row in accounts
        }
        self.holds = {}

    def credit(self, account_id, amount):
        self.accounts[account_id].available += amount

    def debit(self, account_id, amount, receiver):
        self.accounts[account_id].available -= amount
        if receiver is not None:
            self.credit(receiver, amount)

    def reserve(self, seq, account_id, amount, receiver):
        self.debit(account_id, amount, None)
        self.holds[seq] = Hold(account_id, amount, receiver)

    def resolve(self, seq, legitimate):
        hold = self.holds.pop(seq, None)
        if hold is None:
            return
        if not legitimate:
            self.credit(hold.account_id, hold.amount)
        elif hold.receiver is not None:
            self.credit(hold.receiver, hold.amount)
