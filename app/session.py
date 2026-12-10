import asyncio
from collections import Counter, deque
from dataclasses import dataclass
from heapq import heappop, heappush
import logging
import math

from app.ledger import Ledger
from app.response import ACK, COMPILE_FAILED, MISMATCH, STALE, error
from app.rules.ast import Outcome, RuleSet
from app.rules.compiler import COMPILE_BUDGET
from app.rules.features import MONEY
from app.validate import Event, InvalidEvent, validate_accounts

LOG = logging.getLogger(__name__)
RETENTION_SECONDS = 2 * 60 * 60


@dataclass
class Entry:
    event: Event
    future: asyncio.Future
    compilation: asyncio.Task | None


class Session:
    def __init__(self, config, compiler, process_event):
        self.loop = asyncio.get_running_loop()
        self.compiler = compiler
        self.process_event = process_event
        self.ledger = Ledger(config["accounts"])
        self.rules = RuleSet(Outcome(**config["rules"]["default"]))
        self.gap_seconds = config["gap_timeout_ms"] / 1000
        self.hold_capacity = config["hold_capacity_per_hour"]
        self.hold_count = Counter()
        self.history = []
        self.processed = {}
        self.confirmed_fraud = set()
        self.next_seq = 1
        self.pending = {}
        self.pending_seqs = []
        self.completed = {}
        # Record only the arrivals that extend the known sequence frontier.
        # Each record covers the previously unseen interval below its seq.
        self.observations = deque()
        self.worker = None
        self.timer = None
        self.last_activity = self.loop.time()

    def _gap_deadline(self, seq):
        for frontier, deadline in self.observations:
            if frontier > seq:
                return deadline
        return math.inf

    def submit(self, event, arrived):
        seq = event.seq
        if seq in self.completed:
            key, reply = self.completed[seq]
            self.last_activity = self.loop.time()
            return (reply if key == event.key else MISMATCH), False
        if seq in self.pending:
            entry = self.pending[seq]
            return (
                entry.future if entry.event.key == event.key else MISMATCH
            ), seq > self.next_seq
        if seq < self.next_seq or arrived >= self._gap_deadline(seq):
            return STALE, False
        self.last_activity = self.loop.time()
        compilation = None
        if event.kind in ("SESSION_START", "RULES_UPDATE"):
            rules = (
                event.data["config"]["rules"]
                if event.kind == "SESSION_START"
                else event.data["rules"]
            )
            compilation = asyncio.create_task(
                self.compiler.compile_ruleset(rules, arrived + COMPILE_BUDGET)
            )
        future = self.loop.create_future()
        self.pending[seq] = Entry(event, future, compilation)
        heappush(self.pending_seqs, seq)
        if seq > self.next_seq and (
            not self.observations or seq > self.observations[-1][0]
        ):
            self.observations.append((seq, arrived + self.gap_seconds))
        self._wake()
        return future, seq > self.next_seq

    def _wake(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())

    async def _process(self, entry):
        event = entry.event
        if entry.compilation is not None:
            try:
                compiled = await entry.compilation
            except Exception:
                LOG.exception("ruleset compiler failed")
                return COMPILE_FAILED
            if not compiled.ok:
                return COMPILE_FAILED
            self.rules = compiled.ruleset
            return ACK
        return self.process_event(self, event)

    async def _drain(self):
        while self.pending_seqs:
            candidate = self.pending_seqs[0]
            while self.observations and self.observations[0][0] <= self.next_seq:
                self.observations.popleft()
            if candidate > self.next_seq:
                deadline = self._gap_deadline(self.next_seq)
                if self.loop.time() < deadline:
                    self.timer = self.loop.call_at(deadline, self._wake)
                    return
                # The earliest observation covers every missing seq before candidate.
                self.next_seq = candidate
            entry = self.pending[candidate]
            event = entry.event
            try:
                result = await self._process(entry)
            except Exception:
                LOG.exception("unexpected event processing failure seq=%s", event.seq)
                if event.kind in MONEY:
                    del self.pending[candidate]
                    heappop(self.pending_seqs)
                    if not entry.future.done():
                        entry.future.set_result(error(400, "INVALID_FIELD"))
                    continue
                result = ACK
            self.history.append((event.at, event.data))
            self.processed[event.seq] = event.data
            self.completed[event.seq] = (event.key, result)
            del self.pending[candidate]
            heappop(self.pending_seqs)
            self.next_seq = candidate + 1
            self.last_activity = self.loop.time()
            if not entry.future.done():
                entry.future.set_result(result)

    async def close(self):
        if self.timer is not None:
            self.timer.cancel()
        tasks = [
            entry.compilation for entry in self.pending.values() if entry.compilation
        ]
        if self.worker is not None:
            tasks.append(self.worker)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class SessionStore:
    def __init__(self, compiler, process_event):
        self.compiler = compiler
        self.process_event = process_event
        self.sessions = {}

    def submit(self, event, arrived):
        session = self.sessions.get(event.session_id)
        if session is None:
            if event.kind != "SESSION_START":
                raise InvalidEvent("UNKNOWN_SESSION")
            session = Session(event.data["config"], self.compiler, self.process_event)
            self.sessions[event.session_id] = session
        validate_accounts(event, session.ledger.accounts)
        return session.submit(event, arrived)

    async def sweep(self):
        while True:
            await asyncio.sleep(60)
            cutoff = asyncio.get_running_loop().time() - RETENTION_SECONDS
            for session_id, session in list(self.sessions.items()):
                if not session.pending and session.last_activity < cutoff:
                    del self.sessions[session_id]

    async def close(self):
        await asyncio.gather(*(session.close() for session in self.sessions.values()))
