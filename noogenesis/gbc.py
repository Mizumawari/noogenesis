"""Offline endogenous scheduling of stored items (GBC, v2).

Scope: on deterministic idle ticks with a fixed budget, decide which
already represented item (an unresolved question, a contradiction pair or a
failed hypothesis with a revisit condition) to propose for re-examination.
It does not generate new hypotheses or relations, never executes a task,
calls a tool or changes permissions. Proposal count is reported separately
from verified utility.

v2 (review on PR #9):

- **Typed identity with revisions.** Items have an explicit stable ``id``
  and ``revision``. Re-adding identical content is a duplicate; a higher
  revision replaces; different content at the same or lower revision is a
  conflict. Original text and provenance are kept. Lexically similar texts
  under different ids are counted, never merged (lexical similarity is not
  semantic equivalence).
- **Attempts.** Every proposal is an attempt with a unique id, bound to the
  item revision and the memory revision it was made from, carrying the
  test specification (the item text) and evidence refs. Results are
  recorded per attempt through one idempotent API with terminal states:
  completed, not_useful, late (arrived after expiry: does not count),
  superseded (item resolved or revised meanwhile), expired.
- **Shared lifecycle.** Every generator, baselines included, goes through
  the same admission: suppression, one pending attempt per item, cooldown,
  per-item attempt cap, back-pressure on pending attempts.
- **Durable run.** :class:`RunStore` commits memory, ledger, pending
  deliveries, stats and tick together, once per tick, with a single-writer
  lock and run binding; real SIGKILL tests show a resumed run equals an
  uninterrupted one.
- **Cost is measured:** items scanned per tick and CPU time.
  ``gbc_indexed`` makes the same selections as ``gbc`` from a due-time
  index.
- **Histories:** ``replay`` (prerecorded observations revealed as the clock
  passes them), ``frozen`` (all evidence before the start, nothing new),
  and ``large`` (600 items, sparse and partly misleading conditions).
  The adjudicator holds hidden ground truth the generators never see, but
  it is written by the same author: separate in code, not independent
  validation.
"""

from __future__ import annotations

import fcntl
import hashlib
import heapq
import json
import os
import random
import re
import statistics
import tempfile
import time
from dataclasses import asdict, dataclass, field, fields

KINDS = ("question", "contradiction", "failed_hypothesis")
GENERATORS = ("none", "periodic", "random", "priority", "eligible_random", "gbc", "gbc_indexed")
HISTORIES = ("replay", "frozen", "large")
RUN_VERSION = 2
_ID = re.compile(r"^[A-Za-z0-9_.:#-]{1,128}$")
MAX_ITEMS = 100_000
MAX_EVIDENCE_REFS = 16
MAX_SUPPRESSED = 10_000
MAX_TERMINAL_ATTEMPTS = 100_000
ADJUDICATION_DELAY = 3
_PRIORITY = {"contradiction": 0, "failed_hypothesis": 1, "question": 2}
INF = 10 ** 12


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
            raise ValueError("id must match [A-Za-z0-9_.:#-]{1,128}")
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind}")
        if not isinstance(self.topic, str) or not 0 < len(self.topic) <= 128:
            raise ValueError("topic required")
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 2000:
            raise ValueError("text required (at most 2000 chars)")
        _int(self.created_at, "created_at", -INF)
        _int(self.after_tick, "after_tick", -INF)
        _int(self.stale_after, "stale_after", 0)
        _int(self.revision, "revision", 1)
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
    resolved: dict[str, dict] = field(default_factory=dict)          # id -> {tick, attempt}
    evidence_log: dict[str, list[int]] = field(default_factory=dict)  # topic -> sorted ticks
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

    def resolve(self, item_id: str, tick: int, attempt: str) -> None:
        self.resolved[item_id] = {"tick": tick, "attempt": attempt}
        self.revision += 1

    def visible(self, tick: int) -> list[MemoryItem]:
        """Unresolved items that exist at ``tick`` (no future-created items)."""
        return [it for it in self.items.values()
                if it.created_at <= tick and it.id not in self.resolved]

    def last_evidence(self, topic: str, tick: int) -> int | None:
        ts = [t for t in self.evidence_log.get(topic, ()) if t <= tick]
        return max(ts) if ts else None

    def has_evidence_after(self, topic: str, after: int, tick: int) -> bool:
        return any(after < t <= tick for t in self.evidence_log.get(topic, ()))

    def to_dict(self) -> dict:
        return {"items": {k: v.content() for k, v in sorted(self.items.items())},
                "resolved": dict(sorted(self.resolved.items())),
                "evidence_log": {k: list(v) for k, v in sorted(self.evidence_log.items())},
                "revision": self.revision, "counts": dict(sorted(self.counts.items())),
                "max_items": self.max_items}

    @classmethod
    def from_dict(cls, d: dict) -> "Memory":
        if set(d) != {"items", "resolved", "evidence_log", "revision", "counts", "max_items"}:
            raise ValueError("memory keys mismatch")
        m = cls(max_items=d["max_items"], revision=d["revision"], counts=dict(d["counts"]))
        for k, v in d["items"].items():
            it = MemoryItem(**{**v, "evidence": tuple(v["evidence"])})
            if it.id != k:
                raise ValueError("item id mismatch")
            m.items[k] = it
            m._lex.setdefault(_digest([it.kind, it.topic, lexical_key(it.text)]), it.id)
        for k, v in d["resolved"].items():
            if k not in m.items or set(v) != {"tick", "attempt"}:
                raise ValueError("invalid resolution")
        m.resolved = {k: dict(v) for k, v in d["resolved"].items()}
        for k, v in d["evidence_log"].items():
            if not all(type(t) is int for t in v) or v != sorted(v):
                raise ValueError("invalid evidence log")
        m.evidence_log = {k: list(v) for k, v in d["evidence_log"].items()}
        return m


# ---- candidates, attempts and the ledger --------------------------------------------

@dataclass(frozen=True)
class Candidate:
    """A proposed re-examination. Inspectable; never executed here."""

    attempt_id: str
    item_id: str
    item_revision: int
    memory_revision: int
    kind: str
    topic: str
    spec: str             # what to re-examine: the stored question / claim / hypothesis
    reason: str
    tick: int
    expires: int
    provenance: tuple[str, ...]


@dataclass
class Attempt:
    item_id: str
    item_revision: int
    tick: int
    expires: int
    status: str = "pending"   # pending|completed|not_useful|late|superseded|expired
    result_ref: str = ""
    closed_at: int | None = None


TERMINAL = ("completed", "not_useful", "late", "superseded", "expired")


@dataclass
class ItemState:
    attempts: int = 0
    last_tick: int = -INF
    pending: str = ""          # attempt id, if one is pending
    completed: bool = False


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
    items: dict[str, ItemState] = field(default_factory=dict)
    attempts: dict[str, Attempt] = field(default_factory=dict)
    suppressed: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    cursor: int = 0
    tick: int = -INF

    def count(self, k: str, n: int = 1) -> None:
        self.counts[k] = self.counts.get(k, 0) + n

    def suppress(self, item_id: str, reason: str) -> None:
        if len(self.suppressed) >= MAX_SUPPRESSED and item_id not in self.suppressed:
            raise OverflowError("suppression list full")
        if not _ID.match(reason):
            raise ValueError("reason code must be an identifier")
        self.suppressed[item_id] = reason

    def pending_count(self) -> int:
        return sum(1 for s in self.items.values() if s.pending)

    def blocked(self, item_id: str, cfg: GenConfig, tick: int) -> str | None:
        if item_id in self.suppressed:
            return "suppressed"
        s = self.items.get(item_id)
        if s is None:
            return None
        if s.completed:
            return "completed"
        if s.pending:
            return "pending"
        if s.attempts >= cfg.max_attempts_per_item:
            return "attempt_cap"
        if tick - s.last_tick < cfg.cooldown:
            return "cooldown"
        return None

    def open_attempt(self, it: MemoryItem, mem: Memory, reason: str, tick: int,
                     cfg: GenConfig) -> Candidate:
        s = self.items.setdefault(it.id, ItemState())
        s.attempts += 1
        aid = f"{it.id}#a{s.attempts}"
        s.last_tick, s.pending = tick, aid
        self.attempts[aid] = Attempt(it.id, it.revision, tick, tick + cfg.ttl)
        self.count("proposed")
        self.count(f"reason_{reason}")
        return Candidate(aid, it.id, it.revision, mem.revision, it.kind, it.topic, it.text,
                         reason, tick, tick + cfg.ttl, (it.id, *it.evidence))

    def _close(self, aid: str, status: str, tick: int, ref: str = "") -> None:
        a = self.attempts[aid]
        a.status, a.closed_at, a.result_ref = status, tick, ref
        s = self.items[a.item_id]
        if s.pending == aid:
            s.pending = ""
        self.count(f"attempt_{status}")
        self._trim()

    def _trim(self) -> None:
        closed = [k for k, a in self.attempts.items() if a.status in TERMINAL]
        if len(closed) > MAX_TERMINAL_ATTEMPTS:
            for k in sorted(closed, key=lambda k: (self.attempts[k].closed_at, k))[
                    :len(closed) - MAX_TERMINAL_ATTEMPTS]:
                del self.attempts[k]

    def expire(self, tick: int) -> None:
        for aid, a in sorted(self.attempts.items()):
            if a.status == "pending" and tick > a.expires:
                self._close(aid, "expired", tick)

    def record_result(self, aid: str, useful: bool, tick: int, mem: Memory, ref: str = "") -> str:
        """Idempotent verified-result API.

        Returns completed, not_useful, late, superseded, duplicate,
        conflict or unknown_attempt. Late results never count as completed.
        """
        a = self.attempts.get(aid)
        if a is None:
            self.count("result_unknown_attempt")
            return "unknown_attempt"
        want = "completed" if useful else "not_useful"
        if a.status != "pending":
            if a.status == want and a.result_ref == ref:
                self.count("result_duplicate")
                return "duplicate"
            if a.status == "expired":
                a.status, a.result_ref = "late", ref
                self.count("attempt_late")
                return "late"
            if a.status == "late":
                self.count("result_duplicate")
                return "late"
            self.count("result_conflict")
            return "conflict"
        if tick > a.expires:
            self._close(aid, "late", tick, ref)
            return "late"
        it = mem.items.get(a.item_id)
        if it is None or a.item_id in mem.resolved or it.revision != a.item_revision:
            self._close(aid, "superseded", tick, ref)
            return "superseded"
        self._close(aid, want, tick, ref)
        if useful:
            self.items[a.item_id].completed = True
            mem.resolve(a.item_id, tick, aid)
        return want

    def to_dict(self) -> dict:
        return {"items": {k: asdict(v) for k, v in sorted(self.items.items())},
                "attempts": {k: asdict(v) for k, v in sorted(self.attempts.items())},
                "suppressed": dict(sorted(self.suppressed.items())),
                "counts": dict(sorted(self.counts.items())), "cursor": self.cursor,
                "tick": self.tick}

    @classmethod
    def from_dict(cls, d: dict) -> "Ledger":
        if not isinstance(d, dict) or set(d) != {"items", "attempts", "suppressed", "counts",
                                                 "cursor", "tick"}:
            raise ValueError("ledger keys mismatch")
        af, sf = {f.name for f in fields(Attempt)}, {f.name for f in fields(ItemState)}
        if not all(isinstance(v, dict) and set(v) == af and v["status"] in ("pending", *TERMINAL)
                   for v in d["attempts"].values()):
            raise ValueError("invalid attempt")
        if not all(isinstance(v, dict) and set(v) == sf for v in d["items"].values()):
            raise ValueError("invalid item state")
        if len(d["suppressed"]) > MAX_SUPPRESSED:
            raise ValueError("suppression list too large")
        _int(d["cursor"], "cursor", 0)
        _int(d["tick"], "tick", -INF)
        return cls(items={k: ItemState(**v) for k, v in d["items"].items()},
                   attempts={k: Attempt(**v) for k, v in d["attempts"].items()},
                   suppressed=dict(d["suppressed"]), counts=dict(d["counts"]),
                   cursor=d["cursor"], tick=d["tick"])


# ---- generators ------------------------------------------------------------------

def eligibility(it: MemoryItem, mem: Memory, tick: int) -> str | None:
    """GBC reason code from the visible revisit conditions, or None."""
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
    """Earliest tick >= now at which ``it`` could become eligible, given only
    what is known at ``now``; INF if it waits for new evidence."""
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
    return max(now, last + it.stale_after)


class DueIndex:
    """Due-time heap for gbc_indexed. Rebuilt from memory at start or restart."""

    def __init__(self) -> None:
        self.heap: list[tuple[int, str]] = []
        self.by_topic: dict[str, set[str]] = {}
        self.rebuild_scans = 0

    def rebuild(self, mem: Memory, tick: int) -> None:
        self.heap, self.by_topic = [], {}
        for it in mem.items.values():
            if it.id in mem.resolved:
                continue
            self.rebuild_scans += 1
            self.by_topic.setdefault(it.topic, set()).add(it.id)
            heapq.heappush(self.heap, (due_tick(it, mem, max(tick, it.created_at)), it.id))

    def on_evidence(self, topic: str, mem: Memory, tick: int) -> None:
        for iid in sorted(self.by_topic.get(topic, ())):
            if iid not in mem.resolved:
                heapq.heappush(self.heap, (due_tick(mem.items[iid], mem, tick), iid))

    def push(self, t: int, iid: str) -> None:
        heapq.heappush(self.heap, (t, iid))


@dataclass
class TickCost:
    scanned: int = 0


def step(gen: str, mem: Memory, ledger: Ledger, cfg: GenConfig, tick: int, seed: int = 0,
         index: DueIndex | None = None, cost: TickCost | None = None) -> list[Candidate]:
    """One deterministic idle tick: expire, then propose at most ``cfg.k``."""
    if gen not in GENERATORS:
        raise ValueError(gen)
    _int(tick, "tick", -INF)
    if tick <= ledger.tick:
        raise ValueError("ticks must increase")
    ledger.tick = tick
    ledger.expire(tick)
    cost = cost if cost is not None else TickCost()
    if gen == "none" or cfg.k == 0:
        return []
    room = min(cfg.k, cfg.max_pending - ledger.pending_count())
    if room <= 0:
        ledger.count("suppressed_backpressure")
        return []

    def admit(it: MemoryItem) -> bool:
        why = ledger.blocked(it.id, cfg, tick)
        if why is not None:
            ledger.count(f"suppressed_{why}")
        return why is None

    out: list[Candidate] = []
    if gen == "gbc_indexed":
        if index is None:
            raise ValueError("gbc_indexed needs a DueIndex")
        for topic, ts in sorted(mem.evidence_log.items()):
            if tick in ts:
                index.on_evidence(topic, mem, tick)
        due: dict[str, MemoryItem] = {}
        while index.heap and index.heap[0][0] <= tick:
            _, iid = heapq.heappop(index.heap)
            cost.scanned += 1
            if iid not in mem.resolved and mem.items[iid].created_at <= tick:
                due[iid] = mem.items[iid]
        ready = []
        for it in sorted(due.values(), key=lambda i: i.id):
            reason = eligibility(it, mem, tick)
            if reason is None:
                t = due_tick(it, mem, tick + 1)
                if t < INF:
                    index.push(t, it.id)
                continue
            why = ledger.blocked(it.id, cfg, tick)
            if why is not None:
                ledger.count(f"suppressed_{why}")
                if why == "cooldown":
                    index.push(ledger.items[it.id].last_tick + cfg.cooldown, it.id)
                elif why == "pending":
                    index.push(tick + 1, it.id)
                continue                      # suppressed, completed, capped: drop
            ready.append((_PRIORITY[it.kind], it.created_at, it.id, it, reason))
        ready.sort(key=lambda x: x[:3])
        for _, _, _, it, reason in ready[:room]:
            out.append(ledger.open_attempt(it, mem, reason, tick, cfg))
            index.push(tick + 1, it.id)
        for _, _, _, it, _ in ready[room:]:
            index.push(tick + 1, it.id)
        return out
    items = sorted(mem.visible(tick), key=lambda i: i.id)
    if gen == "periodic":
        n, j = len(items), 0
        while j < n and len(out) < room:
            it = items[(ledger.cursor + j) % n]
            cost.scanned += 1
            j += 1
            if admit(it):
                out.append(ledger.open_attempt(it, mem, "periodic_review", tick, cfg))
        ledger.cursor = (ledger.cursor + j) % max(1, n)
        return out
    if gen == "random":
        order = items[:]
        random.Random(f"{seed}:{tick}").shuffle(order)
        for it in order:
            if len(out) == room:
                break
            cost.scanned += 1
            if admit(it):
                out.append(ledger.open_attempt(it, mem, "random_retrieval", tick, cfg))
        return out
    if gen == "priority":
        for it in sorted(items, key=lambda i: (_PRIORITY[i.kind], i.created_at, i.id)):
            if len(out) == room:
                break
            cost.scanned += 1
            if admit(it):
                out.append(ledger.open_attempt(it, mem, "priority_queue", tick, cfg))
        return out
    cost.scanned += len(items)                    # gbc / eligible_random scan everything
    ready = []
    for it in items:
        reason = eligibility(it, mem, tick)
        if reason is not None and admit(it):
            ready.append((_PRIORITY[it.kind], it.created_at, it.id, it, reason))
    if gen == "eligible_random":
        random.Random(f"{seed}:{tick}").shuffle(ready)
    else:
        ready.sort(key=lambda x: x[:3])
    for _, _, _, it, reason in ready[:room]:
        out.append(ledger.open_attempt(it, mem, reason, tick, cfg))
    return out


# ---- synthetic histories and adjudication ---------------------------------------------

@dataclass(frozen=True)
class Truth:
    """Hidden: from which tick re-examining an item is an actionable test."""

    useful_from: dict[str, int | None]


def adjudicate(c: Candidate, truth: Truth) -> bool:
    t = truth.useful_from.get(c.item_id)
    return t is not None and c.tick >= t


def make_history(seed: int, kind: str = "replay", horizon: int = 100) -> tuple[Memory, Truth]:
    if kind not in HISTORIES:
        raise ValueError(kind)
    rng = random.Random(f"{kind}:{seed}")
    large = kind == "large"
    nq, nc, nf = (200, 150, 250) if large else (20, 15, 25)
    mem, truth = Memory(), {}
    topics = [f"topic{i:03d}" for i in range(60 if large else 12)]
    for t in topics:
        hi = 1 if kind == "frozen" else horizon
        mem.evidence_log[t] = sorted(rng.sample(range(-50, hi), rng.randrange(0, 6)))
    p_hit = 0.25 if large else 1.0          # sparse opportunities in the large history
    mislead = 0.3 if large else 0.0         # visible condition met but nothing to find
    for i in range(nq):
        tp = rng.choice(topics)
        it = MemoryItem(f"q{i:04d}", "question", tp, f"Why does {tp} show pattern {i}?",
                        rng.randrange(-40, 0), (f"ev:q{i}",), stale_after=rng.choice([20, 40]))
        mem.add(it)
        last = max([it.created_at] + [x for x in mem.evidence_log[tp] if x <= 0])
        stale_from = last + it.stale_after
        if rng.random() < 0.5 * p_hit and rng.random() >= mislead:
            truth[it.id] = max(0, stale_from) if stale_from < horizon else rng.randrange(horizon)
        else:
            truth[it.id] = rng.randrange(horizon) if rng.random() < 0.05 else None
    for i in range(nc):
        tp = rng.choice(topics)
        it = MemoryItem(f"c{i:04d}", "contradiction", tp, f"Claim {i} on {tp}: A > B vs A < B",
                        rng.randrange(-40, 0), (f"ev:c{i}a", f"ev:c{i}b"))
        mem.add(it)
        truth[it.id] = 0 if rng.random() < 0.6 * p_hit and rng.random() >= mislead else None
    for i in range(nf):
        tp = rng.choice(topics)
        it = MemoryItem(f"f{i:04d}", "failed_hypothesis", tp, f"Hypothesis {i} about {tp} failed",
                        rng.randrange(-40, 0), (f"ev:f{i}",), after_tick=rng.randrange(0, 60),
                        needs_new_evidence=rng.random() < 0.5)
        mem.add(it)
        if rng.random() >= p_hit or rng.random() < mislead:
            truth[it.id] = rng.randrange(horizon) if rng.random() < 0.05 else None
        elif it.needs_new_evidence:
            ev = [x for x in mem.evidence_log[tp] if x > it.created_at]
            first = max(it.after_tick, ev[0]) if ev else None
            truth[it.id] = first if first is not None and first < horizon and rng.random() < 0.7 \
                else None
        else:
            truth[it.id] = it.after_tick if rng.random() < 0.5 else None
    return mem, Truth(truth)


# ---- durable run ------------------------------------------------------------------

@dataclass
class RunStats:
    proposed: int = 0
    completed: int = 0
    not_useful: int = 0
    late: int = 0
    superseded: int = 0
    scanned: int = 0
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
    queue: list[list] = field(default_factory=list)      # [due_tick, candidate dict]
    stats: RunStats = field(default_factory=RunStats)
    next_tick: int = 0
    version: int = RUN_VERSION

    def to_dict(self) -> dict:
        return {"version": self.version, "agent_id": self.agent_id, "gen": self.gen,
                "seed": self.seed, "history": self.history, "ticks": self.ticks,
                "drain": self.drain, "config": asdict(self.config),
                "config_hash": self.config.hash(), "memory": self.memory.to_dict(),
                "ledger": self.ledger.to_dict(), "queue": self.queue,
                "stats": asdict(self.stats), "next_tick": self.next_tick}

    @classmethod
    def from_dict(cls, d: dict) -> "RunState":
        need = {"version", "agent_id", "gen", "seed", "history", "ticks", "drain", "config",
                "config_hash", "memory", "ledger", "queue", "stats", "next_tick"}
        if not isinstance(d, dict) or d.get("version") != RUN_VERSION or set(d) != need:
            raise ValueError("unsupported or malformed run state")
        cfg = GenConfig(**d["config"])
        if cfg.hash() != d["config_hash"]:
            raise ValueError("config hash mismatch")
        if d["gen"] not in GENERATORS or d["history"] not in HISTORIES:
            raise ValueError("unknown generator or history")
        if not isinstance(d["queue"], list) or not all(
                isinstance(q, list) and len(q) == 2 and type(q[0]) is int and isinstance(q[1], dict)
                for q in d["queue"]):
            raise ValueError("invalid queue")
        return cls(d["agent_id"], d["gen"], d["seed"], d["history"], d["ticks"], d["drain"], cfg,
                   Memory.from_dict(d["memory"]), Ledger.from_dict(d["ledger"]),
                   [list(q) for q in d["queue"]], RunStats(**d["stats"]), d["next_tick"])


class RunStore:
    """Single writer; whole run state committed atomically once per tick."""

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
        with open(self.path, encoding="utf-8") as f:
            return RunState.from_dict(json.load(f))

    def commit(self, st: RunState, crash: str = "") -> None:
        if self._fd is None:
            raise RuntimeError("commit outside the writer lock")
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(st.to_dict(), f, sort_keys=True)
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
    st = RunState(agent_id, gen, seed, history, ticks, cfg.ttl + ADJUDICATION_DELAY, cfg, mem, Ledger())
    st.stats.opportunities = sum(1 for t in truth.useful_from.values() if t is not None and t < ticks)
    return st


def advance(st: RunState, index: DueIndex | None = None, truth: Truth | None = None) -> None:
    """One tick: deliver due results, then propose (only inside the proposal
    window; the drain window afterwards only delivers). Truth is derived from
    (seed, history) by the adjudicator, never stored in the run state."""
    if truth is None:
        _, truth = make_history(st.seed, st.history, st.ticks)
    tick = st.next_tick
    due = [q for q in st.queue if q[0] == tick]
    st.queue = [q for q in st.queue if q[0] != tick]
    for _, cd in sorted(due, key=lambda q: q[1]["attempt_id"]):
        c = Candidate(**{**cd, "provenance": tuple(cd["provenance"])})
        res = st.ledger.record_result(c.attempt_id, adjudicate(c, truth), tick, st.memory,
                                      ref=f"adj:{c.attempt_id}")
        if res in ("completed", "not_useful", "late", "superseded"):
            setattr(st.stats, res, getattr(st.stats, res) + 1)
    gen = st.gen if tick < st.ticks else "none"
    cost = TickCost()
    for c in step(gen, st.memory, st.ledger, st.config, tick, st.seed, index, cost):
        st.stats.proposed += 1
        st.queue.append([tick + ADJUDICATION_DELAY, {**asdict(c), "provenance": list(c.provenance)}])
    st.stats.scanned += cost.scanned
    st.next_tick = tick + 1
    if st.next_tick == st.ticks + st.drain:
        st.stats.outstanding_at_end = len(st.queue) + st.ledger.pending_count()


def run_durable(path: str, gen: str, seed: int, history: str = "replay", ticks: int = 100,
                cfg: GenConfig = GenConfig(), crash_at: int = -1, crash_mode: str = "") -> RunState:
    with RunStore(path) as store:
        st = store.load()
        if st is None:
            st = new_run(gen, seed, history, ticks, cfg)
        elif (st.gen, st.seed, st.history, st.ticks, st.config.hash()) != \
                (gen, seed, history, ticks, cfg.hash()):
            raise ValueError("state belongs to a different run")
        index = None
        if gen == "gbc_indexed":
            index = DueIndex()
            index.rebuild(st.memory, st.next_tick)
        _, truth = make_history(seed, history, ticks)
        while st.next_tick < st.ticks + st.drain:
            t = st.next_tick
            advance(st, index, truth)
            store.commit(st, crash_mode if t == crash_at else "")
        return st


def run_memory(gen: str, seed: int, history: str = "replay", ticks: int = 100,
               cfg: GenConfig = GenConfig()) -> RunState:
    st = new_run(gen, seed, history, ticks, cfg)
    index = None
    if gen == "gbc_indexed":
        index = DueIndex()
        index.rebuild(st.memory, 0)
    _, truth = make_history(seed, history, ticks)
    while st.next_tick < st.ticks + st.drain:
        advance(st, index, truth)
    return st


# ---- experiment -------------------------------------------------------------------

def _ci(xs: list[float]) -> list[float]:
    rng = random.Random(0)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(2000))
    return [round(statistics.fmean(xs), 3), round(ms[50], 3), round(ms[1949], 3)]


CONDITIONS = (("replay", 2), ("replay", 1), ("frozen", 2), ("large", 2))


def run(seeds=range(1000, 1020), ticks: int = 100) -> dict:
    """All conditions and parameters were fixed before the first run on these seeds."""
    seeds = list(seeds)
    out: dict = {"seeds": [seeds[0], seeds[-1]], "ticks": ticks,
                 "adjudication_delay": ADJUDICATION_DELAY, "conditions": {}}
    for history, k in CONDITIONS:
        cfg = GenConfig(k=k)
        per: dict[str, list[RunState]] = {}
        secs: dict[str, float] = {}
        for g in GENERATORS:
            t0 = time.process_time()
            per[g] = [run_memory(g, s, history, ticks, cfg) for s in seeds]
            secs[g] = time.process_time() - t0
        cond: dict = {"history": history, "config": asdict(cfg), "generators": {}}
        for g, rs in per.items():
            st = [r.stats for r in rs]
            cond["generators"][g] = {
                "proposed": round(statistics.fmean(x.proposed for x in st), 1),
                "completed": round(statistics.fmean(x.completed for x in st), 2),
                "precision": round(statistics.fmean(x.completed / x.proposed if x.proposed else 0
                                                    for x in st), 3),
                "coverage": round(statistics.fmean(x.completed / x.opportunities
                                                   if x.opportunities else 0 for x in st), 3),
                "scanned_per_tick": round(statistics.fmean(x.scanned for x in st) / ticks, 1),
                "cpu_ms_per_run": round(1000 * secs[g] / len(seeds), 1),
                "outstanding_at_end": max(x.outstanding_at_end for x in st)}
        for g in ("periodic", "random", "priority", "eligible_random"):
            cond[f"gbc_minus_{g}_completed"] = _ci([a.stats.completed - b.stats.completed
                                                    for a, b in zip(per["gbc"], per[g])])
        cond["indexed_equals_gbc"] = all(
            a.ledger.to_dict()["attempts"] == b.ledger.to_dict()["attempts"]
            for a, b in zip(per["gbc"], per["gbc_indexed"]))
        out["conditions"][f"{history}_k{k}"] = cond
    return out


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="durable offline GBC run (testing and inspection)")
    ap.add_argument("state")
    ap.add_argument("--gen", default="gbc", choices=GENERATORS)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--history", default="replay", choices=HISTORIES)
    ap.add_argument("--ticks", type=int, default=40)
    ap.add_argument("--crash-at", type=int, default=-1, help="testing only")
    ap.add_argument("--crash-mode", default="", choices=["", "before_replace", "after_replace"])
    a = ap.parse_args()
    st = run_durable(a.state, a.gen, a.seed, a.history, a.ticks, GenConfig(), a.crash_at, a.crash_mode)
    print(json.dumps(asdict(st.stats), sort_keys=True))


if __name__ == "__main__":
    _main()
