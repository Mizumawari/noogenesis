"""Offline endogenous scheduling of stored items (GBC, v3).

Scope: on deterministic idle ticks with a fixed budget, decide which
already represented item (an unresolved question, a contradiction pair or a
failed hypothesis with a revisit condition) to propose for re-examination.
It does not generate new hypotheses or relations, never executes a task,
calls a tool or changes permissions. Proposal count is reported separately
from verified utility. Nothing here is host-ready: ``run_durable`` is a
synthetic transaction, not host delivery or outbox integration.

Lifecycle (reviews on PR #9 and #10):

- **Items** have an explicit ``id`` and ``revision``. Identical re-add is a
  duplicate, a higher revision replaces, anything else is a conflict.
  Lexically similar texts under different ids are never merged.
- **Revision policy.** A higher revision reopens the item: a resolution of
  the old revision becomes a tombstone, the per-revision attempt cap and
  cooldown restart, a pending attempt on the old revision is superseded.
  Suppression is by id and survives revisions.
- **Attempts** have ids ``<run>:<item>:r<revision>:a<n>`` (``n`` is
  monotonic per item, so ids are never reused) and are bound to the item
  revision. Other memory changes do not invalidate an attempt.
- **Results** enter only as a :class:`VerifiedResult` from an allowlisted
  reporter, with non-empty evidence, inside the run namespace and causal
  bounds (after the proposal, not after "now"). A useful investigation does
  not have to resolve the item (``resolves_item``). Terminal states:
  useful, not_useful, late (after expiry; never counts), superseded,
  cancelled (suppressed while pending), expired. Conflicting duplicates
  are reported, including late ones; an id whose record was trimmed is
  reported as ``unknown_after_retention``.
- **Selectors.** Baselines (periodic review in id order and in hashed
  order, random, priority), eligibility only (``eligible_random``), fixed
  priority over eligible items (``gbc``), an outcome-adaptive order
  (discounted per-kind success with an optimistic cold start) without and
  with eligibility, and with a bounded audit sample (one slot every
  ``AUDIT_EVERY`` ticks) that bypasses eligibility. Every selector goes
  through the same admission (suppression, one pending attempt, cooldown,
  cap, back-pressure).
- ``gbc_indexed`` is **experimental**: a due-time heap that rebuilds when
  memory or suppression changes and consumes evidence by watermark. Its
  equality with ``gbc`` is tested on fixtures, including dynamic inserts,
  revisions, suppression toggles, skipped ticks and back-pressure; it is not
  claimed in general.
- **Durable run**: memory, ledger, pending deliveries, stats and tick are
  validated (shape, types, bounds and cross-field consistency) and
  committed atomically once per tick under a single-writer lock, bound to
  agent, generator, seed, history, fixture version and config.
"""

from __future__ import annotations

import fcntl
import hashlib
import heapq
import json
import math
import os
import random
import re
import statistics
import tempfile
import time
import tracemalloc
from dataclasses import asdict, dataclass, field, fields

KINDS = ("question", "contradiction", "failed_hypothesis")
GENERATORS = ("none", "periodic", "periodic_hashed", "random", "priority", "eligible_random", "gbc", "gbc_indexed",
              "adaptive_only", "adaptive", "adaptive_audit")
FIXTURE_VERSION = 3
RUN_VERSION = 3
_ID = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
_AID = re.compile(r"^([A-Za-z0-9_.-]{1,64}):([A-Za-z0-9_.-]{1,96}):r(\d+):a(\d+)$")
MAX_ITEMS = 100_000
MAX_TOPICS = 10_000
MAX_EVIDENCE_TICKS = 10_000
MAX_EVIDENCE_REFS = 16
MAX_SUPPRESSED = 10_000
MAX_TERMINAL_ATTEMPTS = 100_000
MAX_TOMBSTONES = 10_000
MAX_RUN_BYTES = 32 * 1024 * 1024
ADJUDICATION_DELAY = 3
GAMMA = 0.98
UCB_C = 0.5
AUDIT_EVERY = 10
_PRIORITY = {"contradiction": 0, "failed_hypothesis": 1, "question": 2}
INF = 10 ** 12
TERMINAL = ("useful", "not_useful", "late", "superseded", "cancelled", "expired")


def _int(v, name: str, lo: int, hi: int = 10 ** 12) -> None:
    if type(v) is not int or not lo <= v <= hi:
        raise ValueError(f"{name} must be an int in [{lo}, {hi}]")


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def lexical_key(text: str) -> str:
    """Case and whitespace only; punctuation such as - < > is kept."""
    return re.sub(r"\s+", " ", text.strip().lower())


# ---- memory --------------------------------------------------------------------

@dataclass(frozen=True)
class MemoryItem:
    id: str
    kind: str
    topic: str
    text: str
    created_at: int
    evidence: tuple[str, ...] = ()
    after_tick: int = 0
    needs_new_evidence: bool = False
    stale_after: int = 0
    revision: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _ID.match(self.id):
            raise ValueError("id must match [A-Za-z0-9_.-]{1,96}")
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind}")
        if not isinstance(self.topic, str) or not 0 < len(self.topic) <= 128:
            raise ValueError("topic required")
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 2000:
            raise ValueError("text required (at most 2000 chars)")
        _int(self.created_at, "created_at", -INF)
        _int(self.after_tick, "after_tick", -INF)
        _int(self.stale_after, "stale_after", 0)
        _int(self.revision, "revision", 1, 10 ** 6)
        if type(self.needs_new_evidence) is not bool:
            raise ValueError("needs_new_evidence must be a bool")
        if not isinstance(self.evidence, tuple) or len(self.evidence) > MAX_EVIDENCE_REFS \
                or not all(isinstance(e, str) and 0 < len(e) <= 256 for e in self.evidence):
            raise ValueError("evidence must be a tuple of up to 16 refs")
        if self.kind == "contradiction" and len(self.evidence) != 2:
            raise ValueError("a contradiction cites exactly two evidence refs")

    def content(self) -> dict:
        d = asdict(self)
        d["evidence"] = list(self.evidence)
        return d


@dataclass
class Memory:
    items: dict[str, MemoryItem] = field(default_factory=dict)
    resolved: dict[str, dict] = field(default_factory=dict)       # id -> {tick, attempt, revision}
    tombstones: list[dict] = field(default_factory=list)          # resolutions of old revisions
    evidence_log: dict[str, list[int]] = field(default_factory=dict)
    revision: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    max_items: int = MAX_ITEMS
    _lex: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    def _count(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    def add(self, item: MemoryItem) -> str:
        """Returns added, duplicate, revised or conflict."""
        old = self.items.get(item.id)
        if old is not None:
            if old.content() == item.content():
                self._count("duplicate")
                return "duplicate"
            if item.revision > old.revision:
                self.items[item.id] = item
                if item.id in self.resolved:              # reopen: keep a tombstone
                    self.tombstones.append({"id": item.id, **self.resolved.pop(item.id)})
                    del self.tombstones[:-MAX_TOMBSTONES]
                    self._count("reopened_by_revision")
                self.revision += 1
                self._count("revised")
                return "revised"
            self._count("conflict")
            return "conflict"
        if len(self.items) >= self.max_items:
            raise OverflowError("memory full")
        lks = _digest([item.kind, item.topic, lexical_key(item.text)])
        if lks in self._lex:
            self._count("lexical_duplicate_kept_separate")
        self._lex.setdefault(lks, item.id)
        self.items[item.id] = item
        self.revision += 1
        self._count("added")
        return "added"

    def add_evidence(self, topic: str, tick: int) -> None:
        ts = self.evidence_log.setdefault(topic, [])
        if len(ts) >= MAX_EVIDENCE_TICKS or len(self.evidence_log) > MAX_TOPICS:
            raise OverflowError("evidence log full")
        ts.append(tick)
        ts.sort()

    def resolve(self, item_id: str, tick: int, attempt: str) -> None:
        self.resolved[item_id] = {"tick": tick, "attempt": attempt,
                                  "revision": self.items[item_id].revision}
        self.revision += 1

    def visible(self, tick: int) -> list[MemoryItem]:
        return [it for it in self.items.values()
                if it.created_at <= tick and it.id not in self.resolved]

    def last_evidence(self, topic: str, tick: int) -> int | None:
        ts = [t for t in self.evidence_log.get(topic, ()) if t <= tick]
        return max(ts) if ts else None

    def has_evidence_after(self, topic: str, after: int, tick: int) -> bool:
        return any(after < t <= tick for t in self.evidence_log.get(topic, ()))

    def to_dict(self) -> dict:
        return {"items": {k: v.content() for k, v in sorted(self.items.items())},
                "resolved": dict(sorted(self.resolved.items())), "tombstones": self.tombstones,
                "evidence_log": {k: list(v) for k, v in sorted(self.evidence_log.items())},
                "revision": self.revision, "counts": dict(sorted(self.counts.items())),
                "max_items": self.max_items}

    @classmethod
    def from_dict(cls, d) -> "Memory":
        need = {"items", "resolved", "tombstones", "evidence_log", "revision", "counts", "max_items"}
        if not isinstance(d, dict) or set(d) != need:
            raise ValueError("memory keys mismatch")
        _int(d["max_items"], "max_items", 1, MAX_ITEMS)
        _int(d["revision"], "memory revision", 0)
        if not isinstance(d["items"], dict) or len(d["items"]) > d["max_items"]:
            raise ValueError("too many items")
        m = cls(max_items=d["max_items"], revision=d["revision"], counts=_counts(d["counts"]))
        for k, v in d["items"].items():
            if not isinstance(v, dict) or set(v) != {f.name for f in fields(MemoryItem)} \
                    or not isinstance(v["evidence"], list):
                raise ValueError("invalid item")
            it = MemoryItem(**{**v, "evidence": tuple(v["evidence"])})
            if it.id != k:
                raise ValueError("item id mismatch")
            m.items[k] = it
            m._lex.setdefault(_digest([it.kind, it.topic, lexical_key(it.text)]), it.id)
        if not isinstance(d["resolved"], dict):
            raise ValueError("invalid resolutions")
        for k, v in d["resolved"].items():
            if k not in m.items or not isinstance(v, dict) or set(v) != {"tick", "attempt", "revision"} \
                    or v["revision"] != m.items[k].revision:
                raise ValueError("invalid resolution")
        m.resolved = {k: dict(v) for k, v in d["resolved"].items()}
        if not isinstance(d["tombstones"], list) or len(d["tombstones"]) > MAX_TOMBSTONES:
            raise ValueError("invalid tombstones")
        m.tombstones = [dict(t) for t in d["tombstones"]]
        ev = d["evidence_log"]
        if not isinstance(ev, dict) or len(ev) > MAX_TOPICS:
            raise ValueError("evidence log too large")
        for k, v in ev.items():
            if not isinstance(v, list) or len(v) > MAX_EVIDENCE_TICKS \
                    or not all(type(t) is int for t in v) or v != sorted(v):
                raise ValueError("invalid evidence log")
        m.evidence_log = {k: list(v) for k, v in ev.items()}
        return m


def _counts(c) -> dict:
    if not isinstance(c, dict) or not all(isinstance(k, str) and type(v) is int and v >= 0
                                          for k, v in c.items()):
        raise ValueError("invalid counters")
    return dict(c)


# ---- candidates, results, ledger --------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    """A proposed re-examination. Inspectable; never executed here."""

    attempt_id: str
    item_id: str
    item_revision: int
    kind: str
    topic: str
    spec: str
    reason: str
    tick: int
    expires: int
    provenance: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedResult:
    """What an authenticated adapter reports about one attempt."""

    attempt_id: str
    useful: bool
    evidence_ref: str
    reporter: str
    at: int
    resolves_item: bool = False

    def __post_init__(self) -> None:
        if type(self.useful) is not bool or type(self.resolves_item) is not bool:
            raise ValueError("useful and resolves_item must be bools")
        if self.resolves_item and not self.useful:
            raise ValueError("only a useful result can resolve an item")
        _int(self.at, "at", -INF)
        for name in ("attempt_id", "evidence_ref", "reporter"):
            v = getattr(self, name)
            if not isinstance(v, str) or len(v) > 256:
                raise ValueError(f"{name} must be a string")


@dataclass
class Attempt:
    item_id: str
    item_revision: int
    kind: str
    tick: int
    expires: int
    status: str = "pending"
    result_ref: str = ""
    useful: bool | None = None
    closed_at: int | None = None


@dataclass
class ItemState:
    revision: int = 1
    attempts: int = 0          # in this revision
    issued: int = 0            # attempt numbers ever issued for this id (ids never reused)
    last_tick: int = -INF
    pending: str = ""
    resolved: bool = False


@dataclass(frozen=True)
class GenConfig:
    k: int = 2
    cooldown: int = 10
    ttl: int = 5
    max_pending: int = 6
    max_attempts_per_item: int = 3

    def __post_init__(self) -> None:
        _int(self.k, "k", 0, 1000)
        _int(self.cooldown, "cooldown", 0)
        _int(self.ttl, "ttl", 1)
        _int(self.max_pending, "max_pending", 1, 100_000)
        _int(self.max_attempts_per_item, "max_attempts_per_item", 1, 1000)

    def hash(self) -> str:
        return _digest(asdict(self))


@dataclass
class Ledger:
    run_id: str = "run"
    trusted: tuple[str, ...] = ("adjudicator",)
    items: dict[str, ItemState] = field(default_factory=dict)
    attempts: dict[str, Attempt] = field(default_factory=dict)
    suppressed: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    kind_stats: dict[str, list] = field(default_factory=dict)    # kind -> [n, s, at]
    cursor: int = 0
    tick: int = -INF
    generation: int = 0          # bumps when suppression or pending state changes outside step

    def __post_init__(self) -> None:
        if not _ID.match(self.run_id) or len(self.run_id) > 64:
            raise ValueError("run_id must be an identifier")

    def count(self, k: str, n: int = 1) -> None:
        self.counts[k] = self.counts.get(k, 0) + n

    # -- admission --

    def sync(self, it: MemoryItem, tick: int) -> None:
        """Apply the revision policy for ``it`` (reopen on a higher revision)."""
        s = self.items.get(it.id)
        if s is None or it.revision <= s.revision:
            return
        if s.pending:
            self._close(s.pending, "superseded", tick)
        s.revision, s.attempts, s.last_tick, s.resolved = it.revision, 0, -INF, False
        self.count("revision_reset")

    def blocked(self, it: MemoryItem, cfg: GenConfig, tick: int) -> str | None:
        if it.id in self.suppressed:
            return "suppressed"
        self.sync(it, tick)
        s = self.items.get(it.id)
        if s is None:
            return None
        if s.resolved:
            return "resolved"
        if s.pending:
            return "pending"
        if s.attempts >= cfg.max_attempts_per_item:
            return "attempt_cap"
        if tick - s.last_tick < cfg.cooldown:
            return "cooldown"
        return None

    def pending_count(self) -> int:
        return sum(1 for s in self.items.values() if s.pending)

    def open_attempt(self, it: MemoryItem, reason: str, tick: int, cfg: GenConfig) -> Candidate:
        s = self.items.setdefault(it.id, ItemState(revision=it.revision))
        s.attempts += 1
        s.issued += 1
        aid = f"{self.run_id}:{it.id}:r{it.revision}:a{s.issued}"
        s.last_tick, s.pending = tick, aid
        self.attempts[aid] = Attempt(it.id, it.revision, it.kind, tick, tick + cfg.ttl)
        self.count("proposed")
        self.count(f"reason_{reason}")
        return Candidate(aid, it.id, it.revision, it.kind, it.topic, it.text, reason, tick,
                         tick + cfg.ttl, (it.id, *it.evidence))

    def suppress(self, item_id: str, reason: str, tick: int) -> None:
        if len(self.suppressed) >= MAX_SUPPRESSED and item_id not in self.suppressed:
            raise OverflowError("suppression list full")
        if not _ID.match(reason):
            raise ValueError("reason code must be an identifier")
        self.suppressed[item_id] = reason
        s = self.items.get(item_id)
        if s is not None and s.pending:
            self._close(s.pending, "cancelled", tick)
        self.generation += 1

    def unsuppress(self, item_id: str) -> None:
        if self.suppressed.pop(item_id, None) is not None:
            self.generation += 1

    def _close(self, aid: str, status: str, tick: int, ref: str = "", useful: bool | None = None) -> None:
        a = self.attempts[aid]
        a.status, a.closed_at, a.result_ref, a.useful = status, tick, ref, useful
        s = self.items[a.item_id]
        if s.pending == aid:
            s.pending = ""
        self.count(f"attempt_{status}")
        closed = [k for k, x in self.attempts.items() if x.status in TERMINAL]
        if len(closed) > MAX_TERMINAL_ATTEMPTS:
            for k in sorted(closed, key=lambda k: (self.attempts[k].closed_at, k))[
                    :len(closed) - MAX_TERMINAL_ATTEMPTS]:
                del self.attempts[k]

    def expire(self, tick: int) -> None:
        for aid in sorted(k for k, a in self.attempts.items()
                          if a.status == "pending" and tick > a.expires):
            self._close(aid, "expired", tick)

    # -- learning signal for adaptive selectors --

    def kind_score(self, kind: str, now: int) -> float:
        n, s, at = self.kind_stats.get(kind, [0.0, 0.0, now])
        f = GAMMA ** max(0, now - at)
        n, s = n * f, s * f
        return (s + 1.0) / (n + 2.0) + UCB_C / math.sqrt(n + 1.0)

    def _learn(self, kind: str, useful: bool, at: int) -> None:
        n, s, t = self.kind_stats.get(kind, [0.0, 0.0, at])
        f = GAMMA ** max(0, at - t)
        self.kind_stats[kind] = [n * f + 1.0, s * f + float(useful), max(at, t)]

    # -- results --

    def record_result(self, r: VerifiedResult, now: int, mem: Memory) -> str:
        m = _AID.match(r.attempt_id)
        if m is None or m.group(1) != self.run_id:
            self.count("result_foreign_or_malformed")
            return "foreign_or_malformed"
        if r.reporter not in self.trusted:
            self.count("result_untrusted")
            return "untrusted"
        if not r.evidence_ref:
            self.count("result_no_evidence")
            return "no_evidence"
        a = self.attempts.get(r.attempt_id)
        if a is None:
            s = self.items.get(m.group(2))
            known = s is not None and int(m.group(4)) <= s.issued
            self.count("result_unknown_after_retention" if known else "result_unknown_attempt")
            return "unknown_after_retention" if known else "unknown_attempt"
        if not a.tick < r.at <= now:
            self.count("result_acausal")
            return "acausal"
        if a.status in ("useful", "not_useful", "late"):
            if a.result_ref == r.evidence_ref and (a.status == "late" or a.useful == r.useful):
                self.count("result_duplicate")
                return "duplicate"
            self.count("result_conflict")
            return "conflict"
        if a.status == "expired":
            a.status, a.result_ref, a.useful = "late", r.evidence_ref, r.useful
            self.count("attempt_late")
            return "late"
        if a.status in ("superseded", "cancelled"):
            self.count("result_after_close")
            return a.status
        if r.at > a.expires:
            self._close(r.attempt_id, "late", r.at, r.evidence_ref, r.useful)
            return "late"
        it = mem.items.get(a.item_id)
        if it is None or it.revision != a.item_revision or a.item_id in mem.resolved:
            self._close(r.attempt_id, "superseded", r.at, r.evidence_ref, r.useful)
            return "superseded"
        if a.item_id in self.suppressed:
            self._close(r.attempt_id, "cancelled", r.at, r.evidence_ref, r.useful)
            return "cancelled"
        status = "useful" if r.useful else "not_useful"
        self._close(r.attempt_id, status, r.at, r.evidence_ref, r.useful)
        self._learn(a.kind, r.useful, r.at)
        if r.resolves_item:
            self.items[a.item_id].resolved = True
            mem.resolve(a.item_id, r.at, r.attempt_id)
            self.count("item_resolved")
        return status

    # -- persistence --

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "trusted": list(self.trusted),
                "items": {k: asdict(v) for k, v in sorted(self.items.items())},
                "attempts": {k: asdict(v) for k, v in sorted(self.attempts.items())},
                "suppressed": dict(sorted(self.suppressed.items())),
                "counts": dict(sorted(self.counts.items())),
                "kind_stats": {k: list(v) for k, v in sorted(self.kind_stats.items())},
                "cursor": self.cursor, "tick": self.tick, "generation": self.generation}

    @classmethod
    def from_dict(cls, d, mem: Memory) -> "Ledger":
        need = {"run_id", "trusted", "items", "attempts", "suppressed", "counts", "kind_stats",
                "cursor", "tick", "generation"}
        if not isinstance(d, dict) or set(d) != need:
            raise ValueError("ledger keys mismatch")
        af, sf = {f.name for f in fields(Attempt)}, {f.name for f in fields(ItemState)}
        if not isinstance(d["attempts"], dict) or not isinstance(d["items"], dict):
            raise ValueError("invalid ledger maps")
        for k, v in d["attempts"].items():
            m = _AID.match(k)
            if not (isinstance(v, dict) and set(v) == af and v["status"] in ("pending", *TERMINAL)
                    and m and m.group(1) == d["run_id"] and m.group(2) == v["item_id"]
                    and int(m.group(3)) == v["item_revision"] and v["kind"] in KINDS
                    and v["item_id"] in mem.items):
                raise ValueError("invalid attempt")
        for k, v in d["items"].items():
            if not (isinstance(v, dict) and set(v) == sf and k in mem.items):
                raise ValueError("invalid item state")
            for n in ("revision", "attempts", "issued"):
                _int(v[n], n, 0)
            if v["pending"] and (v["pending"] not in d["attempts"]
                                 or d["attempts"][v["pending"]]["status"] != "pending"
                                 or d["attempts"][v["pending"]]["item_id"] != k):
                raise ValueError("pending reference mismatch")
        for k, v in d["attempts"].items():
            if v["status"] == "pending" and d["items"].get(v["item_id"], {}).get("pending") != k:
                raise ValueError("pending attempt not referenced by its item")
        if not isinstance(d["suppressed"], dict) or len(d["suppressed"]) > MAX_SUPPRESSED:
            raise ValueError("invalid suppression list")
        if not isinstance(d["kind_stats"], dict) or not all(
                k in KINDS and isinstance(v, list) and len(v) == 3
                and all(isinstance(x, (int, float)) and math.isfinite(x) and x >= 0 for x in v[:2])
                for k, v in d["kind_stats"].items()):
            raise ValueError("invalid kind stats")
        if not isinstance(d["trusted"], list) or not all(isinstance(x, str) for x in d["trusted"]):
            raise ValueError("invalid trusted list")
        _int(d["cursor"], "cursor", 0)
        _int(d["tick"], "tick", -INF)
        _int(d["generation"], "generation", 0)
        return cls(run_id=d["run_id"], trusted=tuple(d["trusted"]),
                   items={k: ItemState(**v) for k, v in d["items"].items()},
                   attempts={k: Attempt(**v) for k, v in d["attempts"].items()},
                   suppressed=dict(d["suppressed"]), counts=_counts(d["counts"]),
                   kind_stats={k: list(v) for k, v in d["kind_stats"].items()},
                   cursor=d["cursor"], tick=d["tick"], generation=d["generation"])


# ---- eligibility and the experimental index -----------------------------------------

def eligibility(it: MemoryItem, mem: Memory, tick: int) -> str | None:
    if it.kind == "contradiction":
        return "contradiction_unresolved"
    if it.kind == "failed_hypothesis":
        if tick < it.after_tick:
            return None
        if it.needs_new_evidence and not mem.has_evidence_after(it.topic, it.created_at, tick):
            return None
        return "revisit_condition_met"
    last = mem.last_evidence(it.topic, tick)
    last = it.created_at if last is None else max(last, it.created_at)
    return "question_stale" if it.stale_after and tick - last >= it.stale_after else None


def due_tick(it: MemoryItem, mem: Memory, now: int) -> int:
    if it.kind == "contradiction":
        return max(now, it.created_at)
    if it.kind == "failed_hypothesis":
        if it.needs_new_evidence and not mem.has_evidence_after(it.topic, it.created_at, now):
            return INF
        return max(now, it.after_tick, it.created_at)
    if not it.stale_after:
        return INF
    last = mem.last_evidence(it.topic, now)
    last = it.created_at if last is None else max(last, it.created_at)
    return max(now, last + it.stale_after, it.created_at)


class DueIndex:
    """Experimental due-time heap. Rebuilds when memory or suppression changes,
    consumes evidence by watermark, and is bounded by periodic compaction."""

    def __init__(self) -> None:
        self.heap: list[tuple[int, str]] = []
        self.by_topic: dict[str, set[str]] = {}
        self.mem_rev = -1
        self.ledger_gen = -1
        self.evidence_wm = -INF
        self.rebuilds = 0

    def sync(self, mem: Memory, ledger: Ledger, tick: int) -> int:
        work = 0
        if mem.revision != self.mem_rev or ledger.generation != self.ledger_gen \
                or len(self.heap) > 4 * len(mem.items) + 64:
            self.heap, self.by_topic = [], {}
            for it in mem.items.values():
                if it.id in mem.resolved:
                    continue
                work += 1
                self.by_topic.setdefault(it.topic, set()).add(it.id)
                heapq.heappush(self.heap, (due_tick(it, mem, tick), it.id))
            self.mem_rev, self.ledger_gen, self.rebuilds = mem.revision, ledger.generation, self.rebuilds + 1
        else:
            for topic, ts in mem.evidence_log.items():
                if any(self.evidence_wm < t <= tick for t in ts):
                    for iid in sorted(self.by_topic.get(topic, ())):
                        if iid not in mem.resolved:
                            work += 1
                            heapq.heappush(self.heap, (due_tick(mem.items[iid], mem, tick), iid))
        self.evidence_wm = tick
        return work


@dataclass
class TickCost:
    scanned: int = 0      # items looked at by the selector
    work: int = 0         # plus list building, eligibility checks, ledger sweeps, index upkeep


def step(gen: str, mem: Memory, ledger: Ledger, cfg: GenConfig, tick: int, seed: int = 0,
         index: DueIndex | None = None, cost: TickCost | None = None) -> list[Candidate]:
    """One deterministic idle tick: expire, then propose at most ``cfg.k``."""
    if gen not in GENERATORS:
        raise ValueError(gen)
    _int(tick, "tick", -INF)
    if tick <= ledger.tick:
        raise ValueError("ticks must increase")
    ledger.tick = tick
    cost = cost if cost is not None else TickCost()
    cost.work += len(ledger.attempts)
    ledger.expire(tick)
    if gen == "gbc_indexed":
        if index is None:
            raise ValueError("gbc_indexed needs a DueIndex")
        cost.work += index.sync(mem, ledger, tick)
    if gen == "none" or cfg.k == 0:
        return []
    room = min(cfg.k, cfg.max_pending - ledger.pending_count())
    if room <= 0:
        ledger.count("suppressed_backpressure")
        return []

    def admit(it: MemoryItem) -> bool:
        why = ledger.blocked(it, cfg, tick)
        if why is not None:
            ledger.count(f"suppressed_{why}")
        return why is None

    out: list[Candidate] = []
    if gen == "gbc_indexed":
        due: dict[str, MemoryItem] = {}
        while index.heap and index.heap[0][0] <= tick:
            _, iid = heapq.heappop(index.heap)
            cost.scanned += 1
            it = mem.items.get(iid)
            if it is not None and iid not in mem.resolved and it.created_at <= tick:
                due[iid] = it
        ready = []
        for it in sorted(due.values(), key=lambda i: i.id):
            cost.work += 1
            reason = eligibility(it, mem, tick)
            if reason is None:
                t = due_tick(it, mem, tick + 1)
                if t < INF:
                    heapq.heappush(index.heap, (t, it.id))
                continue
            why = ledger.blocked(it, cfg, tick)
            if why is not None:
                ledger.count(f"suppressed_{why}")
                if why == "cooldown":
                    heapq.heappush(index.heap, (ledger.items[it.id].last_tick + cfg.cooldown, it.id))
                elif why == "pending":
                    heapq.heappush(index.heap, (tick + 1, it.id))
                continue                  # suppressed/resolved/capped return only via rebuild
            ready.append((_PRIORITY[it.kind], it.created_at, it.id, it, reason))
        ready.sort(key=lambda x: x[:3])
        for _, _, _, it, reason in ready[:room]:
            out.append(ledger.open_attempt(it, reason, tick, cfg))
        for _, _, _, it, _ in ready:
            heapq.heappush(index.heap, (tick + 1, it.id))
        return out
    cost.work += len(mem.items)
    items = sorted(mem.visible(tick), key=lambda i: i.id)
    if gen in ("periodic", "periodic_hashed"):
        if gen == "periodic_hashed":          # same review, order not grouped by id prefix
            items = sorted(items, key=lambda i: hashlib.sha256(i.id.encode()).hexdigest())
        n, j = len(items), 0
        while j < n and len(out) < room:
            it = items[(ledger.cursor + j) % n]
            cost.scanned += 1
            j += 1
            if admit(it):
                out.append(ledger.open_attempt(it, "periodic_review", tick, cfg))
        ledger.cursor = (ledger.cursor + j) % max(1, n)
        return out
    if gen in ("random", "priority", "adaptive_only"):
        if gen == "random":
            order = items[:]
            random.Random(f"{seed}:{tick}").shuffle(order)
        elif gen == "priority":
            order = sorted(items, key=lambda i: (_PRIORITY[i.kind], i.created_at, i.id))
        else:
            sc = {k: ledger.kind_score(k, tick) for k in KINDS}
            order = sorted(items, key=lambda i: (-sc[i.kind], i.created_at, i.id))
        reason = {"random": "random_retrieval", "priority": "priority_queue",
                  "adaptive_only": "adaptive_order"}[gen]
        for it in order:
            if len(out) == room:
                break
            cost.scanned += 1
            if admit(it):
                out.append(ledger.open_attempt(it, reason, tick, cfg))
        return out
    cost.scanned += len(items)
    cost.work += len(items)
    ready = []
    for it in items:
        reason = eligibility(it, mem, tick)
        if reason is not None and admit(it):
            ready.append((it, reason))
    if gen == "eligible_random":
        random.Random(f"{seed}:{tick}").shuffle(ready)
    elif gen == "gbc":
        ready.sort(key=lambda x: (_PRIORITY[x[0].kind], x[0].created_at, x[0].id))
    else:                                           # adaptive, adaptive_audit
        sc = {k: ledger.kind_score(k, tick) for k in KINDS}
        ready.sort(key=lambda x: (-sc[x[0].kind], x[0].created_at, x[0].id))
    if gen == "adaptive_audit" and tick % AUDIT_EVERY == 0:
        # bounded audit: at most one slot every AUDIT_EVERY ticks ignores eligibility
        pool = [x for x in items if ledger.blocked(x, cfg, tick) is None]
        if pool:
            a = random.Random(f"audit:{seed}:{tick}").choice(pool)
            out.append(ledger.open_attempt(a, "audit_sample", tick, cfg))
            ready = [r for r in ready if r[0].id != a.id]
            room -= 1
    for it, reason in ready[:room]:
        out.append(ledger.open_attempt(it, reason, tick, cfg))
    return out


# ---- synthetic histories and adjudication ---------------------------------------------

@dataclass(frozen=True)
class HistorySpec:
    size: str            # small (60 items) | large (600 items)
    prevalence: float    # scales how often a met revisit condition leads to something
    mislead: float       # share of met conditions with nothing to find
    frozen: bool = False


HISTORIES: dict[str, HistorySpec] = {
    "replay": HistorySpec("small", 1.0, 0.0),
    "frozen": HistorySpec("small", 1.0, 0.0, frozen=True),
    "large": HistorySpec("large", 0.25, 0.3),
}
for _s in ("small", "large"):
    for _p in (1.0, 0.25):
        for _m in (0.0, 0.3):
            HISTORIES[f"{_s}-p{_p}-m{_m}"] = HistorySpec(_s, _p, _m)
FACTORIAL = [f"{s}-p{p}-m{m}" for s in ("small", "large") for p in (1.0, 0.25) for m in (0.0, 0.3)]


@dataclass(frozen=True)
class Truth:
    useful_from: dict[str, int | None]


def make_history(seed: int, name: str = "replay", horizon: int = 100) -> tuple[Memory, Truth]:
    """Items and evidence depend only on (size, seed, frozen); hidden truth also
    on prevalence and misleading rate, so factorial cells share histories."""
    if name not in HISTORIES:
        raise ValueError(name)
    spec = HISTORIES[name]
    srng = random.Random(f"structure:{spec.size}:{spec.frozen}:{seed}")
    trng = random.Random(f"truth:{spec.size}:{spec.prevalence}:{spec.mislead}:{spec.frozen}:{seed}")
    large = spec.size == "large"
    nq, nc, nf = (200, 150, 250) if large else (20, 15, 25)
    mem, truth = Memory(), {}
    topics = [f"topic{i:03d}" for i in range(60 if large else 12)]
    for t in topics:
        hi = 1 if spec.frozen else horizon
        mem.evidence_log[t] = sorted(srng.sample(range(-50, hi), srng.randrange(0, 6)))

    def hit(p: float) -> bool:
        a, b = trng.random(), trng.random()
        return a < p * spec.prevalence and b >= spec.mislead

    for i in range(nq):
        tp = srng.choice(topics)
        it = MemoryItem(f"q{i:04d}", "question", tp, f"Why does {tp} show pattern {i}?",
                        srng.randrange(-40, 0), (f"ev:q{i}",), stale_after=srng.choice([20, 40]))
        mem.add(it)
        last = max([it.created_at] + [x for x in mem.evidence_log[tp] if x <= 0])
        stale_from = last + it.stale_after
        if hit(0.5):
            truth[it.id] = max(0, stale_from) if stale_from < horizon else trng.randrange(horizon)
        else:
            truth[it.id] = trng.randrange(horizon) if trng.random() < 0.05 else None
    for i in range(nc):
        tp = srng.choice(topics)
        it = MemoryItem(f"c{i:04d}", "contradiction", tp, f"Claim {i} on {tp}: A > B vs A < B",
                        srng.randrange(-40, 0), (f"ev:c{i}a", f"ev:c{i}b"))
        mem.add(it)
        truth[it.id] = 0 if hit(0.6) else None
    for i in range(nf):
        tp = srng.choice(topics)
        it = MemoryItem(f"f{i:04d}", "failed_hypothesis", tp, f"Hypothesis {i} about {tp} failed",
                        srng.randrange(-40, 0), (f"ev:f{i}",), after_tick=srng.randrange(0, 60),
                        needs_new_evidence=srng.random() < 0.5)
        mem.add(it)
        if not hit(1.0):
            truth[it.id] = trng.randrange(horizon) if trng.random() < 0.05 else None
        elif it.needs_new_evidence:
            ev = [x for x in mem.evidence_log[tp] if x > it.created_at]
            first = max(it.after_tick, ev[0]) if ev else None
            truth[it.id] = first if first is not None and first < horizon and trng.random() < 0.7 \
                else None
        else:
            truth[it.id] = it.after_tick if trng.random() < 0.5 else None
    return mem, Truth(truth)


def adjudicate(c: Candidate, truth: Truth, at: int) -> VerifiedResult:
    """Same-author adjudicator with hidden truth (separate in code only)."""
    t = truth.useful_from.get(c.item_id)
    useful = t is not None and c.tick >= t
    return VerifiedResult(c.attempt_id, useful, f"adj:{c.attempt_id}", "adjudicator", at,
                          resolves_item=useful)


# ---- durable run ------------------------------------------------------------------

@dataclass
class RunStats:
    proposed: int = 0
    useful: int = 0
    not_useful: int = 0
    late: int = 0
    superseded: int = 0
    cancelled: int = 0
    scanned: int = 0
    work: int = 0
    opportunities: int = 0
    outstanding_at_end: int = 0


@dataclass
class RunState:
    agent_id: str
    gen: str
    seed: int
    history: str
    ticks: int
    drain: int
    config: GenConfig
    memory: Memory
    ledger: Ledger
    queue: list[list] = field(default_factory=list)
    stats: RunStats = field(default_factory=RunStats)
    next_tick: int = 0
    fixture_version: int = FIXTURE_VERSION
    version: int = RUN_VERSION

    def binding(self) -> tuple:
        return (self.agent_id, self.gen, self.seed, self.history, self.ticks, self.drain,
                self.fixture_version, self.config.hash())

    def to_dict(self) -> dict:
        return {"version": self.version, "fixture_version": self.fixture_version,
                "agent_id": self.agent_id, "gen": self.gen, "seed": self.seed,
                "history": self.history, "ticks": self.ticks, "drain": self.drain,
                "config": asdict(self.config), "config_hash": self.config.hash(),
                "memory": self.memory.to_dict(), "ledger": self.ledger.to_dict(),
                "queue": self.queue, "stats": asdict(self.stats), "next_tick": self.next_tick}

    @classmethod
    def from_dict(cls, d) -> "RunState":
        need = {"version", "fixture_version", "agent_id", "gen", "seed", "history", "ticks",
                "drain", "config", "config_hash", "memory", "ledger", "queue", "stats", "next_tick"}
        if not isinstance(d, dict) or set(d) != need or d["version"] != RUN_VERSION:
            raise ValueError("unsupported or malformed run state")
        if d["fixture_version"] != FIXTURE_VERSION:
            raise ValueError("fixture version mismatch")
        if not isinstance(d["config"], dict) or set(d["config"]) != {f.name for f in fields(GenConfig)}:
            raise ValueError("invalid config")
        cfg = GenConfig(**d["config"])
        if cfg.hash() != d["config_hash"]:
            raise ValueError("config hash mismatch")
        if d["gen"] not in GENERATORS or d["history"] not in HISTORIES \
                or not isinstance(d["agent_id"], str) or not _ID.match(d["agent_id"]):
            raise ValueError("unknown generator, history or agent")
        for n in ("seed", "ticks", "drain", "next_tick"):
            _int(d[n], n, 0 if n != "seed" else -INF)
        mem = Memory.from_dict(d["memory"])
        led = Ledger.from_dict(d["ledger"], mem)
        if d["next_tick"] != (0 if led.tick == -INF else led.tick + 1):
            raise ValueError("next_tick and ledger tick diverge")
        if d["next_tick"] > d["ticks"] + d["drain"]:
            raise ValueError("next_tick beyond the run")
        if not isinstance(d["stats"], dict) or set(d["stats"]) != {f.name for f in fields(RunStats)}:
            raise ValueError("invalid stats")
        for k, v in d["stats"].items():
            _int(v, k, 0)
        cf = {f.name for f in fields(Candidate)}
        pending = {k for k, a in led.attempts.items() if a.status == "pending"}
        if not isinstance(d["queue"], list) or len(d["queue"]) > len(led.attempts):
            raise ValueError("invalid queue")
        seen = set()
        for q in d["queue"]:
            if not (isinstance(q, list) and len(q) == 2 and type(q[0]) is int
                    and q[0] >= d["next_tick"] and isinstance(q[1], dict) and set(q[1]) == cf
                    and q[1]["attempt_id"] in led.attempts and q[1]["attempt_id"] not in seen):
                raise ValueError("invalid queue entry")
            seen.add(q[1]["attempt_id"])
        if not pending <= seen:
            raise ValueError("pending attempt without a scheduled delivery")
        return cls(d["agent_id"], d["gen"], d["seed"], d["history"], d["ticks"], d["drain"], cfg,
                   mem, led, [list(q) for q in d["queue"]], RunStats(**d["stats"]), d["next_tick"],
                   d["fixture_version"])


class RunStore:
    """Single writer; validated run state committed atomically once per tick."""

    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        self._fd: int | None = None

    def __enter__(self) -> "RunStore":
        fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise RuntimeError("another writer holds the run lock") from None
        self._fd = fd
        d, base = os.path.split(self.path)
        for name in os.listdir(d):
            if name.startswith(f".{base}.tmp."):
                os.unlink(os.path.join(d, name))
        return self

    def __exit__(self, *exc) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def load(self) -> RunState | None:
        if not os.path.exists(self.path):
            return None
        if os.path.getsize(self.path) > MAX_RUN_BYTES:
            raise ValueError("run state exceeds MAX_RUN_BYTES")
        with open(self.path, encoding="utf-8") as f:
            return RunState.from_dict(json.load(f))

    def commit(self, st: RunState, crash: str = "") -> None:
        if self._fd is None:
            raise RuntimeError("commit outside the writer lock")
        d_ = st.to_dict()
        RunState.from_dict(json.loads(json.dumps(d_)))      # validate before commit
        data = json.dumps(d_, sort_keys=True)
        if len(data.encode()) > MAX_RUN_BYTES:
            raise ValueError("run state exceeds MAX_RUN_BYTES; not committed")
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            if crash == "before_replace":
                os.kill(os.getpid(), 9)
            os.replace(tmp, self.path)
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            if crash == "after_replace":
                os.kill(os.getpid(), 9)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def new_run(gen: str, seed: int, history: str = "replay", ticks: int = 100,
            cfg: GenConfig = GenConfig(), agent_id: str = "agent") -> RunState:
    mem, truth = make_history(seed, history, ticks)
    st = RunState(agent_id, gen, seed, history, ticks, cfg.ttl + ADJUDICATION_DELAY, cfg, mem,
                  Ledger(run_id=f"{agent_id}-{gen}-{seed}"))
    st.stats.opportunities = sum(1 for t in truth.useful_from.values() if t is not None and t < ticks)
    return st


def advance(st: RunState, truth: Truth, index: DueIndex | None = None,
            proposed_log: dict | None = None) -> None:
    tick = st.next_tick
    due = sorted((q for q in st.queue if q[0] == tick), key=lambda q: q[1]["attempt_id"])
    st.queue = [q for q in st.queue if q[0] != tick]
    for _, cd in due:
        c = Candidate(**{**cd, "provenance": tuple(cd["provenance"])})
        res = st.ledger.record_result(adjudicate(c, truth, tick), tick, st.memory)
        if res in ("useful", "not_useful", "late", "superseded", "cancelled"):
            setattr(st.stats, res, getattr(st.stats, res) + 1)
    gen = st.gen if tick < st.ticks else "none"
    cost = TickCost()
    for c in step(gen, st.memory, st.ledger, st.config, tick, st.seed, index, cost):
        st.stats.proposed += 1
        if proposed_log is not None:
            proposed_log.setdefault(c.item_id, tick)
        st.queue.append([tick + ADJUDICATION_DELAY, {**asdict(c), "provenance": list(c.provenance)}])
    st.stats.scanned += cost.scanned
    st.stats.work += cost.work
    st.next_tick = tick + 1
    if st.next_tick == st.ticks + st.drain:
        st.stats.outstanding_at_end = len(st.queue) + st.ledger.pending_count()


def run_durable(path: str, gen: str, seed: int, history: str = "replay", ticks: int = 100,
                cfg: GenConfig = GenConfig(), crash_at: int = -1, crash_mode: str = "",
                create: bool = False) -> RunState:
    """Synthetic transaction for crash tests; not host delivery."""
    with RunStore(path) as store:
        st = store.load()
        if st is None:
            if not create:
                raise FileNotFoundError("no run state; pass create=True to start a new run")
            st = new_run(gen, seed, history, ticks, cfg)
        want = new_run(gen, seed, history, ticks, cfg).binding()
        if st.binding() != want:
            raise ValueError("state belongs to a different run")
        index = DueIndex() if gen == "gbc_indexed" else None
        _, truth = make_history(seed, history, ticks)
        while st.next_tick < st.ticks + st.drain:
            t = st.next_tick
            advance(st, truth, index)
            store.commit(st, crash_mode if t == crash_at else "")
        return st


def run_memory(gen: str, seed: int, history: str = "replay", ticks: int = 100,
               cfg: GenConfig = GenConfig(), proposed_log: dict | None = None) -> RunState:
    st = new_run(gen, seed, history, ticks, cfg)
    index = DueIndex() if gen == "gbc_indexed" else None
    _, truth = make_history(seed, history, ticks)
    while st.next_tick < st.ticks + st.drain:
        advance(st, truth, index, proposed_log)
    return st


# ---- experiment -------------------------------------------------------------------

def _ci(xs: list[float]) -> list[float]:
    rng = random.Random(0)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(2000))
    return [round(statistics.fmean(xs), 3), round(ms[50], 3), round(ms[1949], 3)]


COMPARED = ("periodic", "periodic_hashed", "random", "priority", "eligible_random", "gbc",
            "adaptive_only", "adaptive", "adaptive_audit")


def _starvation(seed: int, history: str, ticks: int, log: dict) -> dict:
    """Share of opportunities (by kind) never proposed before the horizon."""
    mem, truth = make_history(seed, history, ticks)
    out = {}
    for kind in KINDS:
        opp = [i for i, t in truth.useful_from.items()
               if t is not None and t < ticks and mem.items[i].kind == kind]
        if opp:
            out[kind] = sum(1 for i in opp if i not in log) / len(opp)
    return out


def decisions(st: RunState) -> dict:
    """Attempts without the run-id prefix, for comparing selectors."""
    return {k.split(":", 1)[1]: {**asdict(v), "result_ref": v.result_ref.split(":", 2)[-1]}
            for k, v in st.ledger.attempts.items()}


def run(seeds=range(1000, 1020), ticks: int = 100) -> dict:
    """Conditions and parameters were fixed before the first run on these seeds."""
    seeds = list(seeds)
    out: dict = {"seeds": [seeds[0], seeds[-1]], "ticks": ticks, "fixture_version": FIXTURE_VERSION,
                 "adjudication_delay": ADJUDICATION_DELAY, "conditions": {}}
    conditions = [("replay", 2), ("replay", 1), ("frozen", 2)] + [(h, 2) for h in FACTORIAL]
    for history, k in conditions:
        cfg = GenConfig(k=k)
        gens = COMPARED + (("gbc_indexed",) if HISTORIES[history].size == "small" else ())
        per: dict[str, list[RunState]] = {}
        starve: dict[str, list[dict]] = {}
        secs: dict[str, float] = {}
        for g in gens:
            t0 = time.process_time()
            per[g], starve[g] = [], []
            for s in seeds:
                log: dict = {}
                per[g].append(run_memory(g, s, history, ticks, cfg, log))
                starve[g].append(_starvation(s, history, ticks, log))
            secs[g] = time.process_time() - t0
        cond: dict = {"history": asdict(HISTORIES[history]), "config": asdict(cfg), "generators": {}}
        for g, rs in per.items():
            st = [r.stats for r in rs]
            cond["generators"][g] = {
                "proposed": round(statistics.fmean(x.proposed for x in st), 1),
                "useful": round(statistics.fmean(x.useful for x in st), 2),
                "precision": round(statistics.fmean(x.useful / x.proposed if x.proposed else 0
                                                    for x in st), 3),
                "coverage": round(statistics.fmean(x.useful / x.opportunities
                                                   if x.opportunities else 0 for x in st), 3),
                "starved": {kind: round(statistics.fmean(d[kind] for d in starve[g] if kind in d), 3)
                            for kind in KINDS if any(kind in d for d in starve[g])},
                "scanned_per_tick": round(statistics.fmean(x.scanned for x in st) / ticks, 1),
                "work_per_tick": round(statistics.fmean(x.work for x in st) / ticks, 1),
                "cpu_ms_per_run": round(1000 * secs[g] / len(seeds), 1),
                "outstanding_at_end": max(x.outstanding_at_end for x in st)}
        for g in COMPARED:
            if g != "gbc":
                cond[f"gbc_minus_{g}_useful"] = _ci([a.stats.useful - b.stats.useful
                                                     for a, b in zip(per["gbc"], per[g])])
        for g in ("periodic", "periodic_hashed", "eligible_random", "gbc", "adaptive_only"):
            cond[f"adaptive_minus_{g}_useful"] = _ci([a.stats.useful - b.stats.useful
                                                      for a, b in zip(per["adaptive"], per[g])])
        if "gbc_indexed" in per:
            cond["indexed_equals_gbc"] = all(decisions(a) == decisions(b)
                                             for a, b in zip(per["gbc"], per["gbc_indexed"]))
        out["conditions"][f"{history}_k{k}"] = cond
    tracemalloc.start()
    peaks = {}
    for g in COMPARED:
        tracemalloc.reset_peak()
        run_memory(g, seeds[0], "large", ticks)
        peaks[g] = round(tracemalloc.get_traced_memory()[1] / 1024, 1)
    tracemalloc.stop()
    out["peak_kib_large_one_run"] = peaks
    return out


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="durable offline GBC run (testing and inspection)")
    ap.add_argument("state")
    ap.add_argument("--gen", default="gbc", choices=GENERATORS)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--history", default="replay", choices=sorted(HISTORIES))
    ap.add_argument("--ticks", type=int, default=40)
    ap.add_argument("--create", action="store_true", help="start a new run if no state exists")
    ap.add_argument("--crash-at", type=int, default=-1, help="testing only")
    ap.add_argument("--crash-mode", default="", choices=["", "before_replace", "after_replace"])
    a = ap.parse_args()
    st = run_durable(a.state, a.gen, a.seed, a.history, a.ticks, GenConfig(), a.crash_at,
                     a.crash_mode, a.create)
    print(json.dumps(asdict(st.stats), sort_keys=True))


if __name__ == "__main__":
    _main()
