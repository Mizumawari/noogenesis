"""Offline endogenous candidate generation (GBC, first bounded version).

Generative Background Cognition here means: with no new external stimulus,
on deterministic idle ticks with a finite budget, look at typed memory
(unresolved questions, contradiction pairs, failed hypotheses with revisit
conditions) and propose inspectable candidate tasks. It never executes a
task, calls a tool, or changes permissions. Proposal count is reported
separately from verified utility.

Scope: this is endogenous *scheduling* of already represented items (which
stored question, contradiction or failed hypothesis to revisit now). It does
not generate new hypotheses or new relations. ``make_history`` is a causal
replay of prerecorded observations (evidence ticks are revealed as the
clock passes them), not a frozen no-input condition.

Pieces:

- :class:`MemoryItem` - typed, with evidence references and a visible
  revisit condition. Items are deduplicated on insert by a semantic key
  (kind, topic, normalised text), so a duplicate storm collapses to one.
- :class:`Ledger` - durable record of what was proposed: per semantic key
  first/last tick, status (pending, expired, adjudicated), cooldown,
  suppression with reason codes, and counters. Saved atomically; a restart
  from the ledger continues exactly as an uninterrupted run.
- Generators with the same per-tick budget ``k``: ``none``, ``periodic``
  (round-robin review), ``random`` (random retrieval), ``priority`` (a
  static priority queue with cooldown) and ``gbc`` (eligibility from the
  revisit conditions, cooldown, expiry, back-pressure and dedup).
- :func:`adjudicate` - an independent judge that sees hidden ground truth
  the generators never see, and decides whether a candidate was an
  actionable, novel test at that tick. The fixture is synthetic and written
  by the same author as the generators: the GBC eligibility rules are
  aligned with the hidden truth by construction, so a GBC win here only
  shows the machinery works, not that it finds real opportunities.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import statistics
import tempfile
from dataclasses import asdict, dataclass, field

KINDS = ("question", "contradiction", "failed_hypothesis")
GENERATORS = ("none", "periodic", "random", "priority", "gbc")
LEDGER_VERSION = 1


def _key(*parts) -> str:
    return hashlib.sha256(json.dumps(list(parts), separators=(",", ":")).encode()).hexdigest()[:24]


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


@dataclass(frozen=True)
class MemoryItem:
    kind: str
    topic: str
    text: str
    created_at: int
    evidence: tuple[str, ...] = ()
    after_tick: int = 0               # failed hypothesis: earliest revisit
    needs_new_evidence: bool = False  # failed hypothesis: only after new evidence on topic
    stale_after: int = 0              # question: revisit when no evidence for this long
    resolved: bool = False

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind}")
        if not self.topic or not normalise(self.text):
            raise ValueError("topic and text required")
        if self.kind == "contradiction" and len(self.evidence) != 2:
            raise ValueError("a contradiction cites exactly two evidence refs")

    @property
    def key(self) -> str:
        return _key(self.kind, self.topic, normalise(self.text))


@dataclass
class Memory:
    """Read-only for generators. Evidence log: topic -> sorted ticks."""

    items: dict[str, MemoryItem] = field(default_factory=dict)
    evidence_log: dict[str, list[int]] = field(default_factory=dict)
    inserts_deduplicated: int = 0

    def add(self, item: MemoryItem) -> str:
        if item.key in self.items:
            self.inserts_deduplicated += 1
        else:
            self.items[item.key] = item
        return item.key

    def resolve(self, key: str) -> None:
        it = self.items[key]
        self.items[key] = MemoryItem(**{**asdict(it), "evidence": it.evidence, "resolved": True})

    def last_evidence(self, topic: str, before: int) -> int | None:
        ts = [t for t in self.evidence_log.get(topic, ()) if t <= before]
        return max(ts) if ts else None

    def has_evidence_after(self, topic: str, after: int, until: int) -> bool:
        return any(after < t <= until for t in self.evidence_log.get(topic, ()))


@dataclass(frozen=True)
class Candidate:
    """A proposed task. Inspectable; never executed here."""

    key: str              # semantic key of the item it is about
    kind: str
    topic: str
    reason: str           # reason code
    tick: int
    expires: int
    provenance: tuple[str, ...]


@dataclass
class LedgerEntry:
    first_tick: int
    last_tick: int
    proposals: int = 1
    status: str = "pending"     # pending | expired | adjudicated_useful | adjudicated_not_useful


@dataclass
class Ledger:
    entries: dict[str, LedgerEntry] = field(default_factory=dict)
    suppressed: dict[str, str] = field(default_factory=dict)    # key -> reason
    counts: dict[str, int] = field(default_factory=dict)
    cursor: int = 0                                           # periodic review position
    tick: int = -1
    version: int = LEDGER_VERSION

    def count(self, k: str, n: int = 1) -> None:
        self.counts[k] = self.counts.get(k, 0) + n

    def to_dict(self) -> dict:
        return {"version": self.version, "tick": self.tick, "cursor": self.cursor,
                "entries": {k: asdict(v) for k, v in sorted(self.entries.items())},
                "suppressed": dict(sorted(self.suppressed.items())),
                "counts": dict(sorted(self.counts.items()))}

    @classmethod
    def from_dict(cls, d: dict) -> "Ledger":
        if not isinstance(d, dict) or d.get("version") != LEDGER_VERSION:
            raise ValueError("unsupported ledger version")
        if set(d) != {"version", "tick", "cursor", "entries", "suppressed", "counts"}:
            raise ValueError("ledger keys mismatch")
        entries = {k: LedgerEntry(**v) for k, v in d["entries"].items()}
        if any(e.status not in ("pending", "expired", "adjudicated_useful",
                                "adjudicated_not_useful") for e in entries.values()):
            raise ValueError("invalid ledger status")
        return cls(entries=entries, suppressed=dict(d["suppressed"]), counts=dict(d["counts"]),
                   cursor=int(d["cursor"]), tick=int(d["tick"]))

    def save(self, path: str) -> None:
        d = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @classmethod
    def load(cls, path: str) -> "Ledger":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


@dataclass(frozen=True)
class GenConfig:
    k: int = 2                 # proposals per idle tick (the equal cost)
    cooldown: int = 10         # ticks before the same key may be proposed again
    ttl: int = 5               # pending candidate expires after this many ticks
    max_pending: int = 6       # back-pressure: no new proposals while this many are pending
    max_proposals_per_key: int = 3

    def __post_init__(self) -> None:
        if min(self.k, self.cooldown, self.ttl, self.max_pending, self.max_proposals_per_key) < 0:
            raise ValueError("config values must be >= 0")


# ---- generators -------------------------------------------------------------

_PRIORITY = {"contradiction": 0, "failed_hypothesis": 1, "question": 2}


def _eligible(it: MemoryItem, mem: Memory, tick: int) -> str | None:
    """GBC eligibility. Returns a reason code, or None."""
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


def _expire(ledger: Ledger, cfg: GenConfig, tick: int) -> None:
    for e in ledger.entries.values():
        if e.status == "pending" and tick - e.last_tick >= cfg.ttl:
            e.status = "expired"
            ledger.count("expired")


def _blocked(ledger: Ledger, cfg: GenConfig, key: str, tick: int) -> str | None:
    if key in ledger.suppressed:
        return "suppressed"
    e = ledger.entries.get(key)
    if e is None:
        return None
    if e.status.startswith("adjudicated"):
        return "already_adjudicated"
    if e.status == "pending":
        return "pending"
    if tick - e.last_tick < cfg.cooldown:
        return "cooldown"
    if e.proposals >= cfg.max_proposals_per_key:
        return "proposal_cap"
    return None


def _record(ledger: Ledger, c: Candidate) -> None:
    e = ledger.entries.get(c.key)
    if e is None:
        ledger.entries[c.key] = LedgerEntry(c.tick, c.tick)
    else:
        e.last_tick, e.proposals, e.status = c.tick, e.proposals + 1, "pending"
    ledger.count("proposed")
    ledger.count(f"reason_{c.reason}")


def _cand(it: MemoryItem, reason: str, tick: int, cfg: GenConfig) -> Candidate:
    return Candidate(it.key, it.kind, it.topic, reason, tick, tick + cfg.ttl, (it.key, *it.evidence))


def step(gen: str, mem: Memory, ledger: Ledger, cfg: GenConfig, tick: int,
         seed: int = 0) -> list[Candidate]:
    """One deterministic idle tick. Returns at most ``cfg.k`` candidates."""
    if gen not in GENERATORS:
        raise ValueError(gen)
    if tick <= ledger.tick:
        raise ValueError("ticks must increase")
    ledger.tick = tick
    _expire(ledger, cfg, tick)
    if gen == "none" or cfg.k == 0:
        return []
    open_items = sorted((it for it in mem.items.values() if not it.resolved), key=lambda i: i.key)
    out: list[Candidate] = []
    if gen == "periodic":                      # fixed review: walk the list, k per tick
        n = len(open_items)
        for j in range(min(cfg.k, n)):
            it = open_items[(ledger.cursor + j) % n]
            out.append(_cand(it, "periodic_review", tick, cfg))
        ledger.cursor = (ledger.cursor + len(out)) % max(1, n)
    elif gen == "random":                      # random retrieval, may repeat
        rng = random.Random(f"{seed}:{tick}")
        for it in rng.sample(open_items, min(cfg.k, len(open_items))):
            out.append(_cand(it, "random_retrieval", tick, cfg))
    elif gen == "priority":                    # static priority + cooldown, no eligibility
        order = sorted(open_items, key=lambda i: (_PRIORITY[i.kind], i.created_at, i.key))
        for it in order:
            if len(out) == cfg.k:
                break
            if _blocked(ledger, cfg, it.key, tick) is None:
                out.append(_cand(it, "priority_queue", tick, cfg))
    else:                                      # gbc
        pending = sum(e.status == "pending" for e in ledger.entries.values())
        if pending >= cfg.max_pending:
            ledger.count("suppressed_backpressure")
            return []
        scored = []
        for it in open_items:
            reason = _eligible(it, mem, tick)
            if reason is None:
                continue
            why = _blocked(ledger, cfg, it.key, tick)
            if why is not None:
                ledger.count(f"suppressed_{why}")
                continue
            scored.append((_PRIORITY[it.kind], it.created_at, it.key, it, reason))
        for *_, it, reason in sorted(scored, key=lambda x: x[:3])[:min(cfg.k, cfg.max_pending - pending)]:
            out.append(_cand(it, reason, tick, cfg))
    for c in out:
        if gen in ("priority", "gbc") or c.key not in ledger.entries:
            _record(ledger, c)
        else:                                  # baselines may repeat; count it
            e = ledger.entries[c.key]
            if e.status.startswith("adjudicated"):
                ledger.count("repeat_after_adjudication")
            e.last_tick, e.proposals = c.tick, e.proposals + 1
            if not e.status.startswith("adjudicated"):
                e.status = "pending"
            ledger.count("proposed")
    return out


# ---- independent adjudication and the synthetic fixture ----------------------

@dataclass(frozen=True)
class Truth:
    """Hidden ground truth: from which tick revisiting an item is an actionable test."""

    useful_from: dict[str, int | None]


def adjudicate(c: Candidate, truth: Truth, done: set[str]) -> bool:
    """Independent judge: actionable now, and not already completed."""
    t = truth.useful_from.get(c.key)
    return t is not None and c.tick >= t and c.key not in done


def make_history(seed: int, n_questions: int = 20, n_contra: int = 15, n_failed: int = 25,
                 horizon: int = 100) -> tuple[Memory, Truth]:
    """A synthetic memory snapshot. Evidence ticks are part of the recorded
    history; nothing arrives from outside during a run."""
    rng = random.Random(seed)
    mem, truth = Memory(), {}
    topics = [f"topic{i:02d}" for i in range(12)]
    for t in topics:
        mem.evidence_log[t] = sorted(rng.sample(range(-50, horizon), rng.randrange(0, 6)))
    for i in range(n_questions):
        tp = rng.choice(topics)
        it = MemoryItem("question", tp, f"why does {tp} behave like pattern {i}", rng.randrange(-40, 0),
                        (f"ev:q{i}",), stale_after=rng.choice([20, 40]))
        mem.add(it)
        # a stale question is worth reopening 50% of the time; a fresh one 10%
        last = max([it.created_at] + [x for x in mem.evidence_log[tp] if x <= 0])
        stale_from = last + it.stale_after
        if rng.random() < (0.5 if stale_from < horizon else 0.1):
            truth[it.key] = max(0, stale_from) if stale_from < horizon else rng.randrange(horizon)
        else:
            truth[it.key] = None
    for i in range(n_contra):
        tp = rng.choice(topics)
        it = MemoryItem("contradiction", tp, f"claim {i} on {tp} conflicts", rng.randrange(-40, 0),
                        (f"ev:c{i}a", f"ev:c{i}b"))
        mem.add(it)
        truth[it.key] = 0 if rng.random() < 0.6 else None
    for i in range(n_failed):
        tp = rng.choice(topics)
        it = MemoryItem("failed_hypothesis", tp, f"hypothesis {i} about {tp} failed",
                        rng.randrange(-40, 0), (f"ev:f{i}",), after_tick=rng.randrange(0, 60),
                        needs_new_evidence=rng.random() < 0.5)
        mem.add(it)
        if it.needs_new_evidence:
            ev = [x for x in mem.evidence_log[tp] if x > it.created_at]
            first = max(it.after_tick, ev[0]) if ev else None
            truth[it.key] = first if first is not None and first < horizon and rng.random() < 0.7 \
                else (rng.randrange(horizon) if rng.random() < 0.1 else None)
        else:
            truth[it.key] = it.after_tick if rng.random() < 0.5 else None
    return mem, Truth(truth)


@dataclass
class RunStats:
    generator: str
    proposed: int = 0
    useful: int = 0
    repeats: int = 0
    opportunities: int = 0

    @property
    def precision(self) -> float:
        return self.useful / self.proposed if self.proposed else 0.0

    @property
    def coverage(self) -> float:
        return self.useful / self.opportunities if self.opportunities else 0.0


ADJUDICATION_DELAY = 3


def run_generator(gen: str, seed: int, ticks: int = 100, cfg: GenConfig = GenConfig(),
                  ledger_path: str | None = None, restart_every: int = 0) -> tuple[RunStats, Ledger]:
    """Run one generator on one synthetic history.

    Each candidate is judged ``ADJUDICATION_DELAY`` ticks after it is
    proposed (it stays pending meanwhile). A useful candidate completes the
    test: the item is resolved in memory, the same feedback for every
    generator. A not-useful one is marked expired, so it may be proposed
    again after the cooldown. The generator never sees why.
    """
    mem, truth = make_history(seed, horizon=ticks)
    ledger, done = Ledger(), set()
    stats = RunStats(gen, opportunities=sum(t is not None and t < ticks for t in truth.useful_from.values()))
    proposed_keys: set[str] = set()
    queue: list[tuple[int, Candidate]] = []
    for tick in range(ticks):
        if restart_every and ledger_path and tick and tick % restart_every == 0:
            ledger.save(ledger_path)
            ledger = Ledger.load(ledger_path)
        for c in [c for t, c in queue if t == tick]:
            e = ledger.entries[c.key]
            if adjudicate(c, truth, done):
                stats.useful += 1
                done.add(c.key)
                mem.resolve(c.key)
                e.status = "adjudicated_useful"
            elif not e.status.startswith("adjudicated"):
                e.status = "expired"
        queue = [(t, c) for t, c in queue if t != tick]
        for c in step(gen, mem, ledger, cfg, tick, seed):
            stats.proposed += 1
            if c.key in proposed_keys:
                stats.repeats += 1
            proposed_keys.add(c.key)
            queue.append((tick + ADJUDICATION_DELAY, c))
    return stats, ledger


def run(seeds=range(1000, 1020), ticks: int = 100, ks=(2, 1)) -> dict:
    """Both budgets were declared before either was run on these seeds."""
    seeds = list(seeds)
    out: dict = {"seeds": [seeds[0], seeds[-1]], "ticks": ticks,
                 "adjudication_delay": ADJUDICATION_DELAY, "conditions": {}}

    def ci(xs: list[float]) -> list[float]:
        rng = random.Random(0)
        ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(2000))
        return [round(statistics.fmean(xs), 3), round(ms[50], 3), round(ms[1949], 3)]

    for k in ks:
        cfg = GenConfig(k=k)
        per = {g: [run_generator(g, s, ticks, cfg)[0] for s in seeds] for g in GENERATORS}
        cond: dict = {"config": asdict(cfg), "generators": {}}
        for g, rs in per.items():
            cond["generators"][g] = {
                "proposed": round(statistics.fmean(r.proposed for r in rs), 1),
                "useful": round(statistics.fmean(r.useful for r in rs), 2),
                "precision": round(statistics.fmean(r.precision for r in rs), 3),
                "coverage": round(statistics.fmean(r.coverage for r in rs), 3),
                "repeats": round(statistics.fmean(r.repeats for r in rs), 1)}
        for g in ("periodic", "random", "priority"):
            cond[f"gbc_minus_{g}_useful"] = ci([a.useful - b.useful for a, b in zip(per["gbc"], per[g])])
            cond[f"gbc_minus_{g}_precision"] = ci([a.precision - b.precision
                                                   for a, b in zip(per["gbc"], per[g])])
        out["conditions"][f"k={k}"] = cond
    return out
