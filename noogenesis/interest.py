"""Typed outcomes, research questions and a persistent interest state (v3).

Smallest piece of the "persistent feedback loop" from issue #5: the outcome
of processing a stimulus updates a per-individual state, and that state
changes what is selected next. It is separate from the escalation outbox:
an outbox ack means "delivered", an outcome records what was found.

Guarantees and limits (reviews on PR #8):

- **Outcome identity.** An outcome is identified by a full SHA-256 digest
  of the canonical JSON of its origin ``(source, id)``. One origin carries
  exactly one immutable outcome: re-applying it is a no-op (duplicate); a
  different outcome with the same origin is quarantined (conflict). A
  revised finding must use a new origin (for example ``id`` plus a
  revision suffix). Identities are kept for ``replay_horizon`` of event
  time.
- **Event clock.** Outcomes may arrive late by at most ``reorder_window``;
  older ones are quarantined. Elapsed time is never negative.
- **Atomic apply.** ``apply`` either fully applies an outcome or leaves the
  state unchanged (capacity is checked before any mutation).
- **Evidence authority.** A ``confirmed``/``refuted`` result counts only if
  its reporter is on an explicit allowlist (``trusted_reporters``; empty
  means nobody is trusted) and it cites evidence. The reporter is a
  string, not an authenticated identity: a host must put an adapter that
  authenticates the producer and checks provenance in front of this.
- **Questions are explicit.** Evidence on a topic changes only the topic
  weight. A research question exists only when an outcome names it
  (``question_id``); it is bound to one topic. A refutation closes only the
  question it names, at the earliest refutation time; a refutation of an
  unknown question records it as refuted. The final question state does
  not depend on arrival order. Expiry is derived
  (no evidence for ``question_ttl`` of event time) and computed on read
  without mutating state; late evidence revives a question consistently
  whatever the arrival order. Capacity eviction is recorded.
- **Inconclusive results and merely proposing a task never add interest.**
- **Persistence.** :class:`StateStore` holds a single-writer lock and
  commits the state together with the input binding (cursor plus digest of
  the consumed log prefix) in one atomic replace plus directory fsync.
  :func:`replay_log` is a finite, offline replay of an append-only log; it
  refuses a truncated or replaced log and does not consume a partial last
  line. It is not an outbox transaction and not live ingestion.

Known limits (declared, not fixed here):

- The question table is a bounded cache, not a durable resolution
  registry. Evicting a refuted question also drops its tombstone and topic
  binding, so a later outcome with a new origin can recreate it. Order
  independence of questions holds only without eviction.
- Topic weights depend on arrival order for late evidence (decay is applied
  at the later of the two event times).
- ``replay_log`` reads the whole log and rewrites the state after every
  line: bounded offline inputs only, no throughput claim.
- Host authentication and an outcome/outbox transaction remain gates for
  any host integration.

Nothing here calls a model.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field, fields

STATE_VERSION = 3
DISPOSITIONS = ("processed", "rejected", "expired")
RESULTS = ("confirmed", "refuted", "inconclusive")
_ID = re.compile(r"^[A-Za-z0-9_.#-]{1,128}$")
MAX_STR = 512
MAX_TOPICS_LIMIT = 100_000
MAX_SEEN_LIMIT = 1_000_000
MAX_STATE_BYTES = 64 * 1024 * 1024
QUARANTINE_KEEP = 256
EVIDENCE_KEEP = 16


def _finite(*xs) -> bool:
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
               for x in xs)


def _str(x, name: str, maxlen: int = MAX_STR, empty: bool = True) -> None:
    if not isinstance(x, str) or len(x) > maxlen or (not empty and not x):
        raise ValueError(f"{name} must be a string of at most {maxlen} chars")


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Outcome:
    """What processing one stimulus produced (one immutable outcome per origin)."""

    origin: tuple[str, str]
    topic: str
    at: float
    disposition: str
    result: str = "inconclusive"
    reporter: str = ""
    evidence_ref: str = ""
    question_id: str = ""
    info_predicted: float = 0.0
    info_observed: float = 0.0
    follow_up: str = ""
    version: int = STATE_VERSION

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != STATE_VERSION:
            raise ValueError(f"unsupported outcome version {self.version!r}")
        if self.disposition not in DISPOSITIONS:
            raise ValueError(f"unknown disposition: {self.disposition}")
        if self.result not in RESULTS:
            raise ValueError(f"unknown result: {self.result}")
        if not _finite(self.at, self.info_predicted, self.info_observed):
            raise ValueError("numbers must be finite")
        if not isinstance(self.origin, tuple) or len(self.origin) != 2:
            raise ValueError("origin must be a (source, id) pair")
        for x in self.origin:
            _str(x, "origin part", 256, empty=False)
        _str(self.topic, "topic", 128, empty=False)
        for name in ("reporter", "evidence_ref", "follow_up"):
            _str(getattr(self, name), name)
        if self.question_id and not _ID.match(self.question_id):
            raise ValueError("question_id must match [A-Za-z0-9_.#-]{1,128}")

    @property
    def key(self) -> str:
        return _digest(list(self.origin))

    def fingerprint(self) -> str:
        d = asdict(self)
        d["origin"] = list(self.origin)
        return _digest(d)


@dataclass
class Interest:
    weight: float = 0.0
    confirmed: int = 0
    refuted: int = 0
    inconclusive: int = 0
    refute_streak: int = 0
    drift_resets: int = 0
    last_updated: float = 0.0


@dataclass
class Question:
    id: str
    topic: str
    opened_at: float
    last_evidence_at: float | None = None      # latest confirming evidence
    status: str = "open"                       # open | refuted (expired is derived)
    evidence: list[list] = field(default_factory=list)   # [at, ref], sorted
    resolution_ref: str = ""
    resolved_at: float | None = None
    revisit_condition: str = "new verified evidence naming this question"

    def view_status(self, now: float, ttl: float) -> str:
        last = self.opened_at if self.last_evidence_at is None else self.last_evidence_at
        if self.status == "open" and now - last > ttl:
            return "expired"
        return self.status


@dataclass(frozen=True)
class Config:
    half_life: float = 200.0
    gain_confirmed: float = 1.0
    gain_refuted: float = -0.5
    gain_inconclusive: float = 0.0
    weight_cap: float = 10.0
    max_topics: int = 256
    max_questions: int = 1024
    question_ttl: float = 2000.0
    reorder_window: float = 0.0
    replay_horizon: float = 1000.0
    max_seen: int = 100_000
    drift_refutes: int = 0                     # 0 disables the streak guard
    trusted_reporters: tuple[str, ...] = ()    # empty: no reporter is trusted
    require_evidence: bool = True

    def __post_init__(self) -> None:
        for f in fields(self):
            v = getattr(self, f.name)
            if f.type == "float" and not _finite(v):
                raise ValueError(f"{f.name} must be a finite number")
            if f.type == "int" and type(v) is not int:
                raise ValueError(f"{f.name} must be an int")
            if f.type == "bool" and type(v) is not bool:
                raise ValueError(f"{f.name} must be a bool")
        if not isinstance(self.trusted_reporters, tuple):
            raise ValueError("trusted_reporters must be a tuple")
        for r in self.trusted_reporters:
            _str(r, "trusted reporter", 128, empty=False)
        if self.half_life <= 0 or self.weight_cap <= 0 or self.question_ttl <= 0:
            raise ValueError("half_life, weight_cap and question_ttl must be positive")
        if not 0 <= self.reorder_window <= self.replay_horizon:
            raise ValueError("need 0 <= reorder_window <= replay_horizon")
        if not 1 <= self.max_topics <= MAX_TOPICS_LIMIT:
            raise ValueError("max_topics out of range")
        if not 1 <= self.max_questions <= MAX_TOPICS_LIMIT:
            raise ValueError("max_questions out of range")
        if not 1 <= self.max_seen <= MAX_SEEN_LIMIT:
            raise ValueError("max_seen out of range")
        if self.drift_refutes < 0:
            raise ValueError("drift_refutes must be >= 0")

    def to_json(self) -> dict:
        d = asdict(self)
        d["trusted_reporters"] = list(self.trusted_reporters)
        return d

    @classmethod
    def from_json(cls, d) -> "Config":
        if not isinstance(d, dict) or set(d) != {f.name for f in fields(cls)}:
            raise ValueError("config keys mismatch")
        d = dict(d)
        if not isinstance(d["trusted_reporters"], list):
            raise ValueError("trusted_reporters must be a list")
        d["trusted_reporters"] = tuple(d["trusted_reporters"])
        return cls(**d)

    def hash(self) -> str:
        return _digest(self.to_json())


class CapacityError(OverflowError):
    """The identity ledger is full; the outcome was not applied."""


@dataclass
class InterestState:
    agent_id: str
    config: Config = field(default_factory=Config)
    topics: dict[str, Interest] = field(default_factory=dict)
    questions: dict[str, Question] = field(default_factory=dict)
    seen: dict[str, list] = field(default_factory=dict)       # key -> [fingerprint, at]
    clock: float = -math.inf
    input: dict = field(default_factory=lambda: {"cursor": 0, "bytes": 0,
                                                 "prefix_sha256": hashlib.sha256(b"").hexdigest()})
    counts: dict[str, int] = field(default_factory=dict)
    quarantine: list[dict] = field(default_factory=list)
    evictions: list[dict] = field(default_factory=list)
    version: int = STATE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not _ID.match(self.agent_id):
            raise ValueError("agent_id must match [A-Za-z0-9_.#-]{1,128}")
        if not isinstance(self.config, Config):
            raise ValueError("config must be a Config")

    @property
    def cursor(self) -> int:
        return self.input["cursor"]

    # ---- reading (never mutates) ----

    def weight(self, topic: str, now: float) -> float:
        it = self.topics.get(topic)
        if it is None:
            return 0.0
        elapsed = max(0.0, now - it.last_updated)
        return it.weight * 0.5 ** (elapsed / self.config.half_life)

    def question_status(self, qid: str, now: float) -> str:
        return self.questions[qid].view_status(now, self.config.question_ttl)

    def open_questions(self, now: float) -> list[Question]:
        ttl = self.config.question_ttl
        return sorted((q for q in self.questions.values() if q.view_status(now, ttl) == "open"),
                      key=lambda q: (q.opened_at, q.id))

    # ---- updating ----

    def _count(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    def _quarantine(self, o: Outcome, reason: str) -> str:
        self._count(f"quarantined_{reason}")
        self.quarantine.append({"origin": list(o.origin), "at": o.at, "reason": reason})
        del self.quarantine[:-QUARANTINE_KEEP]
        return f"quarantined:{reason}"

    def _check(self, o: Outcome) -> str | None:
        """Every reason to refuse, evaluated before any mutation."""
        c = self.config
        prev = self.seen.get(o.key)
        if prev is not None:
            return "duplicate" if prev[0] == o.fingerprint() else "conflict"
        if o.at < self.clock - c.reorder_window:
            return "out_of_order"
        if o.result in ("confirmed", "refuted") and o.disposition == "processed":
            if o.reporter not in c.trusted_reporters:
                return "untrusted"
            if c.require_evidence and not o.evidence_ref:
                return "no_evidence"
        if o.question_id and o.disposition == "processed":
            q = self.questions.get(o.question_id)
            if q is not None and q.topic != o.topic:
                return "question_topic_mismatch"
        new_clock = max(self.clock, o.at)
        horizon = new_clock - c.replay_horizon
        live = sum(1 for v in self.seen.values() if v[1] >= horizon) + 1
        if live > c.max_seen:
            raise CapacityError("identity ledger full within replay_horizon; outcome not applied")
        return None

    def apply(self, o: Outcome) -> str:
        """Apply one outcome atomically.

        Returns ``applied``, ``ignored`` (not processed; identity recorded),
        ``duplicate`` or ``quarantined:<reason>``. Raises
        :class:`CapacityError` without changing the state.
        """
        reason = self._check(o)
        if reason == "duplicate":
            self._count("duplicate")
            return "duplicate"
        if reason is not None:
            return self._quarantine(o, reason)
        c = self.config
        self.seen[o.key] = [o.fingerprint(), o.at]
        self.clock = max(self.clock, o.at)
        horizon = self.clock - c.replay_horizon
        if any(v[1] < horizon for v in self.seen.values()):
            self.seen = {k: v for k, v in self.seen.items() if v[1] >= horizon}
        if o.disposition != "processed":
            self._count("ignored")
            return "ignored"
        it = self.topics.get(o.topic)
        if it is None:
            it = self.topics[o.topic] = Interest(last_updated=o.at)
        now = max(it.last_updated, o.at)
        w = self.weight(o.topic, now)
        gain = {"confirmed": c.gain_confirmed, "refuted": c.gain_refuted,
                "inconclusive": c.gain_inconclusive}[o.result]
        it.weight = min(c.weight_cap, max(0.0, w + gain))
        it.last_updated = now
        if o.result == "confirmed":
            it.confirmed += 1
            it.refute_streak = 0
        elif o.result == "refuted":
            it.refuted += 1
            it.refute_streak += 1
            if c.drift_refutes and it.refute_streak >= c.drift_refutes and it.weight > 0:
                it.weight = 0.0
                it.drift_resets += 1
                self._count("drift_reset")
        else:
            it.inconclusive += 1
        if o.question_id and o.result != "inconclusive":
            self._update_question(o)
        self._count("applied")
        while len(self.topics) > c.max_topics:
            drop = min(self.topics, key=lambda t: (self.weight(t, now), t))
            del self.topics[drop]
        return "applied"

    def _update_question(self, o: Outcome) -> None:
        """Order-independent: the final question depends only on the set of outcomes.

        A refutation naming an unknown question records it as already
        refuted (a tombstone), so a confirmation arriving later cannot
        reopen it.
        """
        q = self.questions.get(o.question_id)
        if q is None:
            q = self.questions[o.question_id] = Question(o.question_id, o.topic, o.at)
        q.opened_at = min(q.opened_at, o.at)
        if o.result == "confirmed":
            q.last_evidence_at = o.at if q.last_evidence_at is None else max(q.last_evidence_at, o.at)
            q.evidence.append([o.at, o.evidence_ref])
            q.evidence.sort()
            del q.evidence[:-EVIDENCE_KEEP]
        elif q.resolved_at is None or (o.at, o.evidence_ref) < (q.resolved_at, q.resolution_ref):
            q.status, q.resolved_at, q.resolution_ref = "refuted", o.at, o.evidence_ref
        if len(self.questions) > self.config.max_questions:
            self._evict_question(o.at)

    def _evict_question(self, now: float) -> None:
        ttl = self.config.question_ttl
        order = sorted(self.questions.values(), key=lambda q: (
            {"refuted": 0, "expired": 1, "open": 2}[q.view_status(now, ttl)],
            q.opened_at if q.last_evidence_at is None else q.last_evidence_at, q.id))
        q = order[0]
        del self.questions[q.id]
        self._count("question_evicted")
        self.evictions.append({"question": q.id, "topic": q.topic, "at": now,
                               "status": q.view_status(now, ttl)})
        del self.evictions[:-QUARANTINE_KEEP]

    # ---- serialisation ----

    def to_dict(self) -> dict:
        return {
            "version": self.version, "agent_id": self.agent_id,
            "config": self.config.to_json(), "config_hash": self.config.hash(),
            "topics": {k: asdict(v) for k, v in sorted(self.topics.items())},
            "questions": {k: asdict(v) for k, v in sorted(self.questions.items())},
            "seen": dict(sorted(self.seen.items())),
            "clock": None if self.clock == -math.inf else self.clock,
            "input": dict(self.input), "counts": dict(sorted(self.counts.items())),
            "quarantine": self.quarantine, "evictions": self.evictions,
        }

    @classmethod
    def from_dict(cls, d, expect_agent: str | None = None,
                  expect_config: Config | None = None) -> "InterestState":
        _validate_state_dict(d)
        cfg = Config.from_json(d["config"])
        if cfg.hash() != d["config_hash"]:
            raise ValueError("config hash mismatch")
        if expect_agent is not None and d["agent_id"] != expect_agent:
            raise ValueError("state belongs to another agent")
        if expect_config is not None and cfg.hash() != expect_config.hash():
            raise ValueError("state was written with a different config")
        topics = {k: Interest(**v) for k, v in d["topics"].items()}
        questions = {k: Question(**v) for k, v in d["questions"].items()}
        if len(topics) > cfg.max_topics or len(questions) > cfg.max_questions \
                or len(d["seen"]) > cfg.max_seen:
            raise ValueError("state exceeds configured bounds")
        for it in topics.values():
            if not 0 <= it.weight <= cfg.weight_cap:
                raise ValueError("topic weight out of range")
        return cls(agent_id=d["agent_id"], config=cfg, topics=topics, questions=questions,
                   seen={k: list(v) for k, v in d["seen"].items()},
                   clock=-math.inf if d["clock"] is None else d["clock"],
                   input=dict(d["input"]), counts=dict(d["counts"]),
                   quarantine=list(d["quarantine"]), evictions=list(d["evictions"]))


def _validate_state_dict(d) -> None:
    need = {"version", "agent_id", "config", "config_hash", "topics", "questions", "seen",
            "clock", "input", "counts", "quarantine", "evictions"}
    if not isinstance(d, dict):
        raise ValueError("state must be an object")
    if type(d.get("version")) is not int or d["version"] != STATE_VERSION:
        raise ValueError(f"unsupported state version {d.get('version')!r}")
    if set(d) != need:
        raise ValueError(f"state keys mismatch: {sorted(set(d) ^ need)}")
    for name in ("topics", "questions", "seen", "input", "counts"):
        if not isinstance(d[name], dict):
            raise ValueError(f"{name} must be an object")
    for name in ("quarantine", "evictions"):
        if not isinstance(d[name], list) or len(d[name]) > QUARANTINE_KEEP \
                or not all(isinstance(x, dict) for x in d[name]):
            raise ValueError(f"{name} malformed")
    if d["clock"] is not None and not _finite(d["clock"]):
        raise ValueError("invalid clock")
    inp = d["input"]
    if set(inp) != {"cursor", "bytes", "prefix_sha256"} or type(inp["cursor"]) is not int \
            or type(inp["bytes"]) is not int or inp["cursor"] < 0 or inp["bytes"] < 0 \
            or not (isinstance(inp["prefix_sha256"], str) and len(inp["prefix_sha256"]) == 64):
        raise ValueError("invalid input binding")
    if not all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in d["counts"].items()):
        raise ValueError("invalid counts")
    for k, v in d["seen"].items():
        if not (isinstance(k, str) and len(k) == 64 and isinstance(v, list) and len(v) == 2
                and isinstance(v[0], str) and len(v[0]) == 64 and _finite(v[1])):
            raise ValueError("invalid seen entry")
    tf = {f.name for f in fields(Interest)}
    for k, v in d["topics"].items():
        if not (isinstance(k, str) and 0 < len(k) <= 128 and isinstance(v, dict) and set(v) == tf):
            raise ValueError("invalid topic entry")
        if not _finite(v["weight"], v["last_updated"]) or not all(
                type(v[n]) is int and v[n] >= 0 for n in tf - {"weight", "last_updated"}):
            raise ValueError("invalid topic values")
    qf = {f.name for f in fields(Question)}
    for k, v in d["questions"].items():
        if not (isinstance(v, dict) and set(v) == qf and _ID.match(k) and v["id"] == k):
            raise ValueError("invalid question entry")
        if v["status"] not in ("open", "refuted") or not isinstance(v["topic"], str) or not v["topic"]:
            raise ValueError("invalid question status or topic")
        if not _finite(v["opened_at"]) or any(
                v[n] is not None and not _finite(v[n]) for n in ("last_evidence_at", "resolved_at")):
            raise ValueError("invalid question timestamps")
        if not isinstance(v["evidence"], list) or len(v["evidence"]) > EVIDENCE_KEEP or not all(
                isinstance(e, list) and len(e) == 2 and _finite(e[0]) and isinstance(e[1], str)
                for e in v["evidence"]):
            raise ValueError("invalid question evidence")


class StateStore:
    """Single-writer store: lock file + atomic replace of state and input binding."""

    def __init__(self, path: str, agent_id: str, config: Config) -> None:
        self.path = os.path.abspath(path)
        self.agent_id, self.config = agent_id, config
        self._lock_fd: int | None = None

    def __enter__(self) -> "StateStore":
        fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise RuntimeError(f"another writer holds {self.path}.lock") from None
        self._lock_fd = fd
        d, base = os.path.split(self.path)
        for name in os.listdir(d):           # orphan temps of this state only, under the lock
            if name.startswith(f".{base}.tmp."):
                os.unlink(os.path.join(d, name))
        return self

    def __exit__(self, *exc) -> None:
        if self._lock_fd is not None:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            os.close(self._lock_fd)
            self._lock_fd = None

    def load(self) -> InterestState:
        if not os.path.exists(self.path):
            return InterestState(self.agent_id, self.config)
        if os.path.getsize(self.path) > MAX_STATE_BYTES:
            raise ValueError("state file exceeds MAX_STATE_BYTES")
        with open(self.path, encoding="utf-8") as f:
            return InterestState.from_dict(json.load(f), self.agent_id, self.config)

    def commit(self, state: InterestState, _crash: str = "") -> None:
        if self._lock_fd is None:
            raise RuntimeError("commit outside the writer lock")
        if state.agent_id != self.agent_id or state.config.hash() != self.config.hash():
            raise ValueError("state does not belong to this store (agent or config differs)")
        data = json.dumps(state.to_dict(), sort_keys=True)
        if len(data.encode()) > MAX_STATE_BYTES:
            raise ValueError("state exceeds MAX_STATE_BYTES; not committed")
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            if _crash == "before_replace":
                os.kill(os.getpid(), 9)
            os.replace(tmp, self.path)
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            if _crash == "after_replace":
                os.kill(os.getpid(), 9)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def outcome_from_json(d: dict) -> Outcome:
    if not isinstance(d, dict) or not isinstance(d.get("origin"), list):
        raise ValueError("malformed outcome record")
    d = dict(d)
    d["origin"] = tuple(d["origin"])
    return Outcome(**d)


class LogMismatch(RuntimeError):
    """The log no longer starts with the prefix the state has consumed."""


def replay_log(log_path: str, state_path: str, agent_id: str, config: Config,
               crash_after: int = -1, crash_mode: str = "before_replace") -> InterestState:
    """Finite offline replay of an append-only JSON-lines outcome log.

    State and the input binding (line cursor, byte offset, SHA-256 of the
    consumed prefix) are committed after each line. On resume the consumed
    prefix must be byte-identical, otherwise :class:`LogMismatch`. A last
    line without a trailing newline is treated as incomplete and left
    unconsumed. ``crash_after``/``crash_mode`` exist only for crash tests.
    """
    with StateStore(state_path, agent_id, config) as store:
        st = store.load()
        with open(log_path, "rb") as f:
            data = f.read()
        inp = st.input
        prefix = data[:inp["bytes"]]
        if len(prefix) != inp["bytes"] or hashlib.sha256(prefix).hexdigest() != inp["prefix_sha256"]:
            raise LogMismatch("log truncated or replaced since the last commit")
        h = hashlib.sha256(prefix)
        pos, i = inp["bytes"], inp["cursor"]
        while True:
            nl = data.find(b"\n", pos)
            if nl < 0:
                if pos < len(data):
                    st._count("partial_tail_seen")
                break
            line = data[pos:nl + 1]
            st.apply(outcome_from_json(json.loads(line)))
            h.update(line)
            pos, i = nl + 1, i + 1
            st.input = {"cursor": i, "bytes": pos, "prefix_sha256": h.hexdigest()}
            store.commit(st, crash_mode if i - 1 == crash_after else "")
        return st


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="offline replay of an outcome log into an interest state")
    ap.add_argument("log")
    ap.add_argument("state")
    ap.add_argument("--agent", default="agent")
    ap.add_argument("--trust", action="append", default=[], help="trusted reporter (repeatable)")
    ap.add_argument("--drift-refutes", type=int, default=0)
    ap.add_argument("--crash-after", type=int, default=-1, help="testing only")
    ap.add_argument("--crash-mode", default="before_replace", choices=["before_replace", "after_replace"])
    a = ap.parse_args()
    st = replay_log(a.log, a.state, a.agent,
                    Config(drift_refutes=a.drift_refutes, trusted_reporters=tuple(a.trust)),
                    a.crash_after, a.crash_mode)
    print(json.dumps({"input": st.input, "counts": st.counts}, sort_keys=True))


if __name__ == "__main__":
    _main()
