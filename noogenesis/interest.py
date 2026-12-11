"""Typed outcomes, open questions and a persistent interest state (v2).

Smallest piece of the "persistent feedback loop" from issue #5: the outcome
of processing a stimulus updates a per-individual state, and that state
changes what is selected next. It is separate from the escalation outbox:
an outbox ack means "delivered", an outcome records what was found.

What v2 guarantees (review on PR #8):

- **Outcome identity.** An outcome is identified by its origin
  ``(source, id)``. Re-applying the same outcome is a no-op (duplicate); a
  different outcome with the same origin is quarantined (conflict).
  Identities are kept for ``replay_horizon`` of event time.
- **Event clock.** Outcomes may arrive late by at most ``reorder_window``;
  older ones are quarantined (the state can no longer prove they are not
  duplicates). Elapsed time is never negative, so a late outcome cannot
  amplify a weight.
- **Evidence authority.** A ``confirmed`` or ``refuted`` result counts only
  when it comes from a trusted reporter and cites evidence; otherwise it is
  quarantined. A result string alone is not verification.
- **Questions are separate from weights.** Each question has an id,
  evidence references, a status and a revisit condition. A refutation
  closes only the question it names.
- **Inconclusive results do not reinforce interest** (gain 0 by default).
- **Drift guard.** ``drift_refutes`` consecutive verified refutations on a
  topic reset its weight to zero (outcome-sensitive forgetting).
- **Persistence.** :class:`StateStore` holds a single-writer lock and
  commits the state *together with the input cursor* in one atomic file
  replace, followed by a directory fsync. After a crash the store resumes
  from the last committed cursor; outcomes re-read after that cursor are
  either new or deduplicated.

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
from dataclasses import asdict, dataclass, field

STATE_VERSION = 2
DISPOSITIONS = ("processed", "rejected", "expired")
RESULTS = ("confirmed", "refuted", "inconclusive")
_ID = re.compile(r"^[A-Za-z0-9_.:#-]{1,128}$")
MAX_TOPICS_LIMIT = 100_000
MAX_SEEN_LIMIT = 1_000_000
QUARANTINE_KEEP = 256


def _finite(*xs: float) -> bool:
    return all(isinstance(x, (int, float)) and math.isfinite(x) for x in xs)


@dataclass(frozen=True)
class Outcome:
    """What processing one stimulus produced.

    ``origin`` is the (source, id) of the triggering event and is the
    outcome's identity. ``reporter`` is who produced the result;
    ``evidence_ref`` points at what supports it. ``question_id`` names the
    question the outcome answers, if any.
    """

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
        if self.disposition not in DISPOSITIONS:
            raise ValueError(f"unknown disposition: {self.disposition}")
        if self.result not in RESULTS:
            raise ValueError(f"unknown result: {self.result}")
        if not _finite(self.at, self.info_predicted, self.info_observed):
            raise ValueError("numbers must be finite")
        if (not isinstance(self.origin, tuple) or len(self.origin) != 2
                or not all(isinstance(x, str) and x for x in self.origin)):
            raise ValueError("origin must be a (source, id) pair of non-empty strings")
        if not self.topic:
            raise ValueError("topic required")

    @property
    def key(self) -> str:
        return f"{self.origin[0]}\x1f{self.origin[1]}"

    def fingerprint(self) -> str:
        d = asdict(self)
        d["origin"] = list(self.origin)
        return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]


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
    status: str = "open"                 # open | refuted | expired
    evidence: list[str] = field(default_factory=list)
    resolution_ref: str = ""
    resolved_at: float | None = None
    revisit_condition: str = "new confirmed evidence on topic"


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
    drift_refutes: int = 0               # 0 disables the drift guard
    trusted_reporters: tuple[str, ...] = ()   # empty: any non-empty reporter
    require_evidence: bool = True

    def __post_init__(self) -> None:
        if not (_finite(self.half_life) and self.half_life > 0):
            raise ValueError("half_life must be finite and positive")
        if not _finite(self.gain_confirmed, self.gain_refuted, self.gain_inconclusive,
                       self.weight_cap, self.question_ttl, self.reorder_window,
                       self.replay_horizon):
            raise ValueError("config numbers must be finite")
        if self.weight_cap <= 0 or self.question_ttl <= 0:
            raise ValueError("weight_cap and question_ttl must be positive")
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

    def hash(self) -> str:
        d = asdict(self)
        d["trusted_reporters"] = list(self.trusted_reporters)
        return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]


@dataclass
class InterestState:
    agent_id: str
    config: Config = field(default_factory=Config)
    topics: dict[str, Interest] = field(default_factory=dict)
    questions: dict[str, Question] = field(default_factory=dict)
    seen: dict[str, list] = field(default_factory=dict)      # key -> [fingerprint, at]
    clock: float = -math.inf
    cursor: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    quarantine: list[dict] = field(default_factory=list)
    version: int = STATE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not _ID.match(self.agent_id):
            raise ValueError("agent_id must match [A-Za-z0-9_.:#-]{1,128}")

    # ---- reading ----

    def weight(self, topic: str, now: float) -> float:
        it = self.topics.get(topic)
        if it is None:
            return 0.0
        elapsed = max(0.0, now - it.last_updated)       # never amplify
        return it.weight * 0.5 ** (elapsed / self.config.half_life)

    def open_questions(self, now: float) -> list[Question]:
        self._expire_questions(now)
        return sorted((q for q in self.questions.values() if q.status == "open"),
                      key=lambda q: (q.opened_at, q.id))

    # ---- updating ----

    def _count(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    def _quarantine(self, o: Outcome, reason: str) -> str:
        self._count(f"quarantined_{reason}")
        self.quarantine.append({"origin": list(o.origin), "at": o.at, "reason": reason})
        del self.quarantine[:-QUARANTINE_KEEP]
        return f"quarantined:{reason}"

    def apply(self, o: Outcome) -> str:
        """Apply one outcome. Returns applied, duplicate, ignored or quarantined:<reason>."""
        c = self.config
        fp = o.fingerprint()
        prev = self.seen.get(o.key)
        if prev is not None:
            if prev[0] == fp:
                self._count("duplicate")
                return "duplicate"
            return self._quarantine(o, "conflict")
        if o.at < self.clock - c.reorder_window:
            return self._quarantine(o, "out_of_order")
        verified = o.result in ("confirmed", "refuted") and o.disposition == "processed"
        if verified:
            if not o.reporter or (c.trusted_reporters and o.reporter not in c.trusted_reporters):
                return self._quarantine(o, "untrusted")
            if c.require_evidence and not o.evidence_ref:
                return self._quarantine(o, "no_evidence")
        # identity is recorded for every accepted outcome, applied or ignored
        self.seen[o.key] = [fp, o.at]
        self.clock = max(self.clock, o.at)
        self._prune_seen()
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
        self._update_questions(o)
        self._count("applied")
        self._evict_topics(now)
        return "applied"

    def _update_questions(self, o: Outcome) -> None:
        q = self.questions.get(o.question_id) if o.question_id else None
        if o.result == "confirmed":
            if q is None:
                qid = o.question_id or f"q:{o.topic}:{o.origin[0]}:{o.origin[1]}"
                if not _ID.match(qid):
                    qid = "q:" + hashlib.sha256(qid.encode()).hexdigest()[:16]
                q = self.questions.setdefault(qid, Question(qid, o.topic, o.at))
            q.evidence.append(o.evidence_ref)
            del q.evidence[:-16]
            if q.status == "expired":           # revisit condition met: reopen
                q.status, q.opened_at, q.resolved_at = "open", o.at, None
        elif o.result == "refuted" and q is not None and q.status == "open":
            q.status, q.resolution_ref, q.resolved_at = "refuted", o.evidence_ref, o.at
        self._expire_questions(o.at)
        if len(self.questions) > self.config.max_questions:
            closed = sorted((q for q in self.questions.values() if q.status != "open"),
                            key=lambda q: (q.resolved_at or q.opened_at, q.id))
            pool = closed or sorted(self.questions.values(), key=lambda q: (q.opened_at, q.id))
            for q in pool[:len(self.questions) - self.config.max_questions]:
                del self.questions[q.id]

    def _expire_questions(self, now: float) -> None:
        for q in self.questions.values():
            if q.status == "open" and now - q.opened_at > self.config.question_ttl:
                q.status, q.resolved_at = "expired", now

    def _prune_seen(self) -> None:
        horizon = self.clock - self.config.replay_horizon
        if len(self.seen) > self.config.max_seen or any(v[1] < horizon for v in self.seen.values()):
            keep = sorted(((v[1], k) for k, v in self.seen.items() if v[1] >= horizon), reverse=True)
            if len(keep) > self.config.max_seen:
                raise OverflowError("max_seen too small for replay_horizon; refusing to forget identities")
            self.seen = {k: self.seen[k] for _, k in sorted(keep, key=lambda x: x[1])}

    def _evict_topics(self, now: float) -> None:
        while len(self.topics) > self.config.max_topics:
            drop = min(self.topics, key=lambda t: (self.weight(t, now), t))
            del self.topics[drop]

    # ---- serialisation ----

    def to_dict(self) -> dict:
        return {
            "version": self.version, "agent_id": self.agent_id,
            "config": {**asdict(self.config), "trusted_reporters": list(self.config.trusted_reporters)},
            "config_hash": self.config.hash(),
            "topics": {k: asdict(v) for k, v in sorted(self.topics.items())},
            "questions": {k: asdict(v) for k, v in sorted(self.questions.items())},
            "seen": dict(sorted(self.seen.items())),
            "clock": None if self.clock == -math.inf else self.clock,
            "cursor": self.cursor, "counts": dict(sorted(self.counts.items())),
            "quarantine": self.quarantine,
        }

    @classmethod
    def from_dict(cls, d: dict, expect_agent: str | None = None,
                  expect_config: Config | None = None) -> "InterestState":
        if not isinstance(d, dict) or d.get("version") != STATE_VERSION:
            raise ValueError(f"unsupported state version {d.get('version') if isinstance(d, dict) else d!r}")
        need = {"agent_id", "config", "config_hash", "topics", "questions", "seen",
                "clock", "cursor", "counts", "quarantine", "version"}
        if set(d) != need:
            raise ValueError(f"state keys mismatch: {sorted(set(d) ^ need)}")
        cfgd = dict(d["config"])
        cfgd["trusted_reporters"] = tuple(cfgd.get("trusted_reporters", ()))
        cfg = Config(**cfgd)
        if cfg.hash() != d["config_hash"]:
            raise ValueError("config hash mismatch")
        if expect_agent is not None and d["agent_id"] != expect_agent:
            raise ValueError("state belongs to another agent")
        if expect_config is not None and cfg.hash() != expect_config.hash():
            raise ValueError("state was written with a different config")
        topics = {k: Interest(**v) for k, v in d["topics"].items()}
        for it in topics.values():
            if not (_finite(it.weight, it.last_updated) and 0 <= it.weight <= cfg.weight_cap):
                raise ValueError("invalid topic weight")
        if len(topics) > cfg.max_topics or len(d["seen"]) > cfg.max_seen:
            raise ValueError("state exceeds configured bounds")
        questions = {k: Question(**v) for k, v in d["questions"].items()}
        if any(q.status not in ("open", "refuted", "expired") for q in questions.values()):
            raise ValueError("invalid question status")
        if not (isinstance(d["cursor"], int) and d["cursor"] >= 0):
            raise ValueError("invalid cursor")
        clock = -math.inf if d["clock"] is None else d["clock"]
        if clock != -math.inf and not _finite(clock):
            raise ValueError("invalid clock")
        return cls(agent_id=d["agent_id"], config=cfg, topics=topics, questions=questions,
                   seen={k: list(v) for k, v in d["seen"].items()}, clock=clock,
                   cursor=d["cursor"], counts=dict(d["counts"]),
                   quarantine=list(d["quarantine"]))


class StateStore:
    """Single-writer store: lock file + atomic replace of state and cursor.

    ``commit`` writes a temp file, fsyncs it, renames it over the state file
    and fsyncs the directory, so a crash leaves either the previous or the
    new (state, cursor) pair, never a mix.
    """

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
        # a crash between temp write and replace leaves an orphan temp file;
        # only this state's temps are removed, under the lock
        d, base = os.path.split(self.path)
        for name in os.listdir(d):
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
        with open(self.path, encoding="utf-8") as f:
            return InterestState.from_dict(json.load(f), self.agent_id, self.config)

    def commit(self, state: InterestState, _crash: str = "") -> None:
        if self._lock_fd is None:
            raise RuntimeError("commit outside the writer lock")
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state.to_dict(), f, sort_keys=True)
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
    d = dict(d)
    d["origin"] = tuple(d["origin"])
    return Outcome(**d)


def replay_log(log_path: str, state_path: str, agent_id: str, config: Config,
               crash_after: int = -1, crash_mode: str = "before_replace") -> InterestState:
    """Apply outcomes from a JSON-lines log, committing state+cursor after each.

    ``crash_after``/``crash_mode`` exist only for crash tests: the process
    SIGKILLs itself during the commit of that line.
    """
    with StateStore(state_path, agent_id, config) as store:
        st = store.load()
        with open(log_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        for i in range(st.cursor, len(lines)):
            st.apply(outcome_from_json(json.loads(lines[i])))
            st.cursor = i + 1
            store.commit(st, crash_mode if i == crash_after else "")
        return st


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="replay an outcome log into an interest state")
    ap.add_argument("log")
    ap.add_argument("state")
    ap.add_argument("--agent", default="agent")
    ap.add_argument("--drift-refutes", type=int, default=0)
    ap.add_argument("--crash-after", type=int, default=-1, help="testing only")
    ap.add_argument("--crash-mode", default="before_replace", choices=["before_replace", "after_replace"])
    a = ap.parse_args()
    st = replay_log(a.log, a.state, a.agent, Config(drift_refutes=a.drift_refutes),
                    a.crash_after, a.crash_mode)
    print(json.dumps({"cursor": st.cursor, "counts": st.counts}, sort_keys=True))


if __name__ == "__main__":
    _main()
