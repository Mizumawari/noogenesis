"""P3: offline recombination of typed evidence into new candidate hypotheses (v2).

A generator combines stored evidence into a **new** typed claim that is not
already in memory and attaches what is needed to test it: the estimand,
the kind of evidence it rests on, its causal assumptions, a competing
explanation with its own prediction, a test protocol and its feasibility,
and every supporting path. Nothing is executed and no model is used.

What a candidate is and is not (post-merge review on PR #11):

- A signed path product from observational relations is a *hypothesis*
  about a total effect, not an identified causal effect. The proposed test
  is an intervention on the cause (randomise ``a``, measure ``c``); the
  competing explanations (common cause, opposing path, reversed direction)
  predict no effect or the opposite sign. Holding a mediator fixed is not
  used as a test, because conditioning cannot separate mediation from
  confounding and can introduce bias.
- ``rescue`` proposes that an effect is present in another context; it
  does not claim the effect exists only there.
- Being new and true in the hidden world is not the same as being a
  verified result; verification needs the feedback loop (next milestone).
- ``rank_score`` orders candidates. It is not a probability; it is
  evaluated by rank quality (AUC), not calibration.

Separation of concerns:

- :class:`MemorySnapshot` is all a generator sees (observations, null
  results, contradictions, already tested moderation hypotheses); it is
  immutable and hashed. :class:`Truth` (hidden graphs) is only used by the
  evaluator.
- A raw contradiction is an observation; a moderation *hypothesis* about
  it is new unless it has itself been tested.
- A null result (tested, no effect) blocks both signs of that effect in
  its context.
- Candidates with the same claim from different templates are merged and
  keep every supporting path.

Cost: generators walk lazy iterators over a small index; every examined
template application or pair, the index build, filtering and pool
handling count as work. The evaluator's opportunity oracle is not counted.

Durable state: :class:`Ledger` is versioned, validated, bound to the
snapshot hash, generator, version, budget and agent, written under a
single-writer lock with directory fsync. A run reloaded from the ledger
equals the uninterrupted run (serialization equivalence; the evaluator's
bookkeeping stays in memory). There is no candidate outbox or verified
feedback here yet.
"""

from __future__ import annotations

import fcntl
import hashlib
import itertools
import json
import os
import random
import statistics
import tempfile
from dataclasses import asdict, dataclass, field

CONTEXTS = ("ctxA", "ctxB", "ctxC")
GEN_VERSION = 2
LEDGER_VERSION = 2
TEMPLATES = ("chain", "rescue", "moderation")
GENERATORS = ("none", "retrieval", "pairwise", "pairwise_filtered", "two_hop", "rescue_only",
              "moderation_only", "bounded")
_GEN_TEMPLATES = {"two_hop": ("chain",), "rescue_only": ("rescue",),
                  "moderation_only": ("moderation",), "bounded": TEMPLATES}
CONDITIONS = ("base", "sparse", "distractors", "incompatible", "no_valid", "confounded",
              "opposing", "correlated_sources", "reversed")
POOL_CAP = 200


# ---- generator-visible memory --------------------------------------------------------

@dataclass(frozen=True)
class Observation:
    id: str
    a: str
    b: str
    sign: int
    ctx: str
    source: str
    strength: float
    protocol: str = "observational"


@dataclass(frozen=True)
class NullResult:
    """A test found no effect of a on c in ctx (blocks both signs there)."""

    id: str
    a: str
    c: str
    ctx: str
    protocol: str = "intervention"
    revision: int = 1


@dataclass(frozen=True)
class Contradiction:
    id: str
    a: str
    b: str
    ctx_pos: str
    ctx_neg: str
    refs: tuple[str, str]


@dataclass(frozen=True)
class MemorySnapshot:
    observations: tuple[Observation, ...]
    nulls: tuple[NullResult, ...] = ()
    contradictions: tuple[Contradiction, ...] = ()
    tested_moderations: tuple[tuple[str, str, str, str], ...] = ()

    def hash(self) -> str:
        d = {"o": [asdict(x) for x in self.observations], "n": [asdict(x) for x in self.nulls],
             "c": [asdict(x) for x in self.contradictions], "m": list(self.tested_moderations)}
        return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()

    def known(self, key: tuple) -> bool:
        """Is this claim already in memory (stated, tested null, or tested moderation)?"""
        if key[0] == "effect":
            _, a, c, sign, ctx = key
            return any(o.a == a and o.b == c and o.sign == sign and o.ctx == ctx
                       for o in self.observations) or \
                any(n.a == a and n.c == c and n.ctx == ctx for n in self.nulls)
        return key[1:] in self.tested_moderations

    def ids(self) -> set[str]:
        return {x.id for x in self.observations} | {x.id for x in self.nulls} | \
            {x.id for x in self.contradictions}


@dataclass(frozen=True)
class Truth:
    graphs: dict


def true_effect(graph: dict, a: str, c: str, max_len: int = 3) -> int:
    """Sign of the summed path effect a -> c (paths up to max_len edges); 0 if none."""
    total, frontier = 0, [(a, 1, 0)]
    while frontier:
        node, sign, depth = frontier.pop()
        if depth == max_len:
            continue
        for (x, y), s in graph.items():
            if x == node:
                if y == c:
                    total += sign * s
                else:
                    frontier.append((y, sign * s, depth + 1))
    return (total > 0) - (total < 0)


def make_world(seed: int, condition: str = "base", n_vars: int = 30) -> tuple[MemorySnapshot, Truth]:
    if condition not in CONDITIONS:
        raise ValueError(condition)
    rng = random.Random(f"{condition}:{seed}")
    vs = [f"v{i:02d}" for i in range(n_vars)]
    p_edge = 0.04 if condition == "sparse" else 0.1
    graphs: dict[str, dict] = {c: {} for c in CONTEXTS}
    if condition == "no_valid":
        for a, b in zip(vs[: n_vars // 2], vs[n_vars // 2:]):
            s = rng.choice([1, -1])
            for c in CONTEXTS:
                graphs[c][(a, b)] = s
    else:
        for i, j in itertools.combinations(range(n_vars), 2):
            if rng.random() < p_edge:
                s = rng.choice([1, -1])
                shared = rng.random() < 0.6
                for c in CONTEXTS:
                    if shared:
                        graphs[c][(vs[i], vs[j])] = s if rng.random() > 0.15 else -s
                    elif rng.random() < 0.4:
                        graphs[c][(vs[i], vs[j])] = rng.choice([1, -1])
    if condition == "opposing":                 # direct edges that cancel two-hop paths
        for c in CONTEXTS:
            g = graphs[c]
            for (a, b), s1 in list(g.items()):
                for (b2, d), s2 in list(g.items()):
                    if b2 == b and (a, d) not in g and rng.random() < 0.5:
                        g[(a, d)] = -s1 * s2
    obs: list[Observation] = []
    distract = 0.3 if condition == "distractors" else 0.05
    home = {v: rng.choice(CONTEXTS) for v in vs}
    n = 0

    def add(a, b, sign, c, src=None, st=None):
        nonlocal n
        n += 1
        obs.append(Observation(f"o{n:03d}", a, b, sign, c, src or f"s{rng.randrange(5)}",
                               st if st is not None else round(rng.uniform(0.5, 1.0), 2)))

    for c in CONTEXTS:
        for (a, b), s in sorted(graphs[c].items()):
            if condition == "incompatible" and c != home[a]:
                continue
            if rng.random() < 0.55:
                sign = -s if rng.random() < distract else s
                if condition == "reversed" and rng.random() < 0.3:
                    a, b = b, a                       # association seen in the wrong direction
                if condition == "correlated_sources" and rng.random() < 0.4:
                    add(a, b, -sign if rng.random() < 0.5 else sign, c, "s0")
                else:
                    add(a, b, sign, c)
    for _ in range(int(len(obs) * distract)):
        a, b = sorted(rng.sample(vs, 2))
        c = rng.choice(CONTEXTS)
        if (a, b) not in graphs[c]:
            add(a, b, rng.choice([1, -1]), c)
    if condition == "confounded":               # hidden common causes create noncausal links
        for k in range(8):
            x, y = sorted(rng.sample(vs, 2))
            c = rng.choice(CONTEXTS)
            if (x, y) not in graphs[c] and true_effect(graphs[c], x, y) == 0:
                s1, s2 = rng.choice([1, -1]), rng.choice([1, -1])
                graphs[c][(f"h{k}", x)], graphs[c][(f"h{k}", y)] = s1, s2
                add(x, y, s1 * s2, c)
    nulls = []
    if condition != "no_valid":
        for k in range(6):                       # random tested nulls
            a, c2 = sorted(rng.sample(vs, 2))
            ctx = rng.choice(CONTEXTS)
            if true_effect(graphs[ctx], a, c2) == 0:
                nulls.append(NullResult(f"n{k}", a, c2, ctx))
        cands = [(a, c2, x) for a, c2 in itertools.permutations(vs, 2) for x in CONTEXTS
                 if true_effect(graphs[x], a, c2) == 0
                 and any(true_effect(graphs[y], a, c2) != 0 for y in CONTEXTS if y != x)]
        for k, (a, c2, x) in enumerate(rng.sample(cands, min(6, len(cands)))):
            nulls.append(NullResult(f"n{k + 6}", a, c2, x))      # nulls with an effect elsewhere
    contra, k = [], 0
    by_rel: dict[tuple, list[Observation]] = {}
    for o in obs:
        by_rel.setdefault((o.a, o.b), []).append(o)
    for (a, b), os_ in sorted(by_rel.items()):
        for p in (o for o in os_ if o.sign > 0):
            for q in (o for o in os_ if o.sign < 0):
                if p.ctx != q.ctx:
                    k += 1
                    contra.append(Contradiction(f"x{k}", a, b, p.ctx, q.ctx, (p.id, q.id)))
    return MemorySnapshot(tuple(obs), tuple(nulls), tuple(contra)), Truth(graphs)


# ---- candidates and templates ---------------------------------------------------------

@dataclass(frozen=True)
class Hypothesis:
    key: tuple
    claim: str
    estimand: str
    evidence_type: str
    assumptions: tuple[str, ...]
    alternative: str
    competing_prediction: str
    test_protocol: str
    feasibility: str
    supports: tuple[tuple[str, tuple[str, ...]], ...]      # (template, provenance) paths
    rank_score: float

    @property
    def template(self) -> str:
        return self.supports[0][0]

    @property
    def provenance(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r for _, p in self.supports for r in p))


def _effect(a, c, sign, ctx, template, refs, score, extra_alt="") -> Hypothesis:
    word = "increases" if sign > 0 else "decreases"
    alt = "a common cause of {a} and {c}; an opposing path; or the association runs from {c} to {a}" \
        .format(a=a, c=c) + extra_alt
    return Hypothesis(
        ("effect", a, c, sign, ctx),
        f"In {ctx}, intervening to raise {a} {word} {c}.",
        f"sign of the total effect of do({a}) on {c} in {ctx}",
        "observational relations combined by template",
        (f"each link is causal and correctly oriented in {ctx}",
         f"no unobserved common cause of {a} and {c}", "no cancelling path"),
        alt, f"no change in {c} (or the opposite sign) under do({a})",
        f"randomise {a} in {ctx} and compare {c} against a control arm",
        f"requires an intervention on {a} in {ctx}",
        ((template, tuple(refs)),), round(score, 3))


def _index(snap: MemorySnapshot) -> dict:
    out: dict[tuple, list[Observation]] = {}
    for o in sorted(snap.observations, key=lambda o: o.id):
        out.setdefault((o.a, o.ctx), []).append(o)
    return out


def template_stream(snap: MemorySnapshot, templates=TEMPLATES):
    """Lazy template applications in a deterministic order."""
    idx = _index(snap)
    if "chain" in templates:
        for o1 in sorted(snap.observations, key=lambda o: o.id):
            for o2 in idx.get((o1.b, o1.ctx), []):
                if o2.b == o1.a:
                    yield None
                    continue
                score = o1.strength * o2.strength * (0.7 if o1.source == o2.source else 1.0)
                yield _effect(o1.a, o2.b, o1.sign * o2.sign, o1.ctx, "chain", (o1.id, o2.id), score)
    if "rescue" in templates:
        for nr in snap.nulls:
            for o1 in sorted(snap.observations, key=lambda o: o.id):
                if o1.a != nr.a or o1.ctx == nr.ctx:
                    yield None
                    continue
                for o2 in idx.get((o1.b, o1.ctx), []):
                    if o2.b == nr.c:
                        yield _effect(nr.a, nr.c, o1.sign * o2.sign, o1.ctx, "rescue",
                                      (nr.id, o1.id, o2.id), 0.8 * o1.strength * o2.strength,
                                      f"; the null in {nr.ctx} may also hold in {o1.ctx}")
    if "moderation" in templates:
        for x in snap.contradictions:
            yield Hypothesis(
                ("moderation", x.a, x.b, x.ctx_pos, x.ctx_neg),
                f"The effect of {x.a} on {x.b} is positive in {x.ctx_pos} and negative in {x.ctx_neg}.",
                f"difference in the sign of do({x.a}) on {x.b} between {x.ctx_pos} and {x.ctx_neg}",
                "two conflicting observational relations",
                ("both observations measure the same relation", "contexts differ in a moderator"),
                "one of the two observations is wrong (noise or a different protocol)",
                "the same sign in both contexts under one protocol",
                f"randomise {x.a} in {x.ctx_pos} and {x.ctx_neg} with one protocol; compare signs",
                f"requires interventions in two contexts",
                (("moderation", (x.id, *x.refs)),), 0.5)


def pairwise_stream(snap: MemorySnapshot, seed: int):
    """Co-occurrence rule: two observations sharing a variable => link the other endpoints."""
    obs = list(snap.observations)
    random.Random(f"pairwise:{seed}").shuffle(obs)
    for o1, o2 in itertools.combinations(obs, 2):
        shared = {o1.a, o1.b} & {o2.a, o2.b}
        if not shared:
            yield None
            continue
        v = sorted(shared)[0]
        x = o1.b if o1.a == v else o1.a
        y = o2.b if o2.a == v else o2.a
        if x == y:
            yield None
            continue
        h = _effect(x, y, o1.sign * o2.sign, o1.ctx, "pairwise", (o1.id, o2.id), 0.5)
        yield (h, o1.ctx == o2.ctx)


def retrieval_stream(snap: MemorySnapshot, seed: int):
    obs = list(snap.observations)
    random.Random(f"retrieval:{seed}").shuffle(obs)
    for o in obs:
        yield _effect(o.a, o.b, o.sign, o.ctx, "retrieval", (o.id,), 0.5)


def make_stream(gen: str, snap: MemorySnapshot, seed: int):
    if gen == "retrieval":
        return retrieval_stream(snap, seed)
    if gen in ("pairwise", "pairwise_filtered"):
        return pairwise_stream(snap, seed)
    return template_stream(snap, _GEN_TEMPLATES[gen])


# ---- durable ledger --------------------------------------------------------------------

def _h_json(h: Hypothesis) -> dict:
    d = asdict(h)
    d["key"] = list(h.key)
    d["assumptions"] = list(h.assumptions)
    d["supports"] = [[t, list(p)] for t, p in h.supports]
    return d


def _h_load(d: dict) -> Hypothesis:
    return Hypothesis(**{**d, "key": tuple(d["key"]), "assumptions": tuple(d["assumptions"]),
                         "supports": tuple((t, tuple(p)) for t, p in d["supports"])})


@dataclass
class Ledger:
    binding: dict
    proposed: list[list] = field(default_factory=list)
    pool: list[dict] = field(default_factory=list)
    cursor: int = 0
    examined: int = 0
    work: int = 0
    tick: int = 0
    version: int = LEDGER_VERSION

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d, binding: dict) -> "Ledger":
        need = {"binding", "proposed", "pool", "cursor", "examined", "work", "tick", "version"}
        if not isinstance(d, dict) or set(d) != need or d["version"] != LEDGER_VERSION:
            raise ValueError("unsupported or malformed ledger")
        if d["binding"] != binding:
            raise ValueError("ledger belongs to another snapshot, generator, budget or agent")
        for k in ("cursor", "examined", "work", "tick"):
            if type(d[k]) is not int or d[k] < 0:
                raise ValueError(f"invalid {k}")
        if not isinstance(d["pool"], list) or len(d["pool"]) > POOL_CAP or \
                not isinstance(d["proposed"], list):
            raise ValueError("invalid pool or proposals")
        pool = [_h_json(_h_load(x)) for x in d["pool"]]
        return cls(binding=dict(binding), proposed=[list(x) for x in d["proposed"]], pool=pool,
                   cursor=d["cursor"], examined=d["examined"], work=d["work"], tick=d["tick"])


class LedgerStore:
    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        self._fd: int | None = None

    def __enter__(self) -> "LedgerStore":
        fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise RuntimeError("another writer holds the ledger lock") from None
        self._fd = fd
        return self

    def __exit__(self, *exc) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def save(self, led: Ledger) -> None:
        if self._fd is None:
            raise RuntimeError("save outside the writer lock")
        d = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}.tmp.", dir=d)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(led.to_dict(), f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def load(self, binding: dict) -> Ledger:
        with open(self.path) as f:
            return Ledger.from_dict(json.load(f), binding)


# ---- generation ---------------------------------------------------------------------------

class Search:
    """A generator's lazy search position; rebuilt from the ledger cursor after a reload."""

    def __init__(self, gen: str, snap: MemorySnapshot, seed: int, cursor: int = 0) -> None:
        self.gen, self.snap, self.seed = gen, snap, seed
        self.it = make_stream(gen, snap, seed) if gen != "none" else iter(())
        self.pos = 0
        self.exhausted = False
        self.restart_work = len(snap.observations)            # index / shuffle build
        for _ in range(cursor):
            self._next()
            self.restart_work += 1

    def _next(self):
        try:
            x = next(self.it)
        except StopIteration:
            if self.gen in ("retrieval", "pairwise"):         # memoryless baselines cycle
                self.it = make_stream(self.gen, self.snap, self.seed)
                try:
                    x = next(self.it)
                except StopIteration:
                    self.exhausted = True
                    return None
            else:
                self.exhausted = True
                return None
        self.pos += 1
        return x


def binding_for(gen: str, snap: MemorySnapshot, k: int, compute: int, agent: str = "agent") -> dict:
    return {"snapshot": snap.hash(), "generator": gen, "gen_version": GEN_VERSION, "k": k,
            "compute": compute, "agent": agent}


def generate(gen: str, snap: MemorySnapshot, ledger: Ledger, search: Search, k: int,
             compute: int) -> list[Hypothesis]:
    """One tick: examine at most ``compute`` applications/pairs, keep what passes
    the generator's filters in the pool, propose at most ``k``."""
    if gen not in GENERATORS:
        raise ValueError(gen)
    ledger.tick += 1
    if gen == "none":
        return []
    filtered = gen not in ("retrieval", "pairwise")
    seen = {tuple(x) for x in ledger.proposed}
    pool = [_h_load(d) for d in ledger.pool]
    by_key = {h.key: i for i, h in enumerate(pool)}
    used = 0
    while used < compute and not search.exhausted:
        x = search._next()
        if search.exhausted:
            break
        used += 1
        if x is None:
            continue
        if gen.startswith("pairwise"):
            h, same_ctx = x
            if gen == "pairwise_filtered" and not same_ctx:
                continue
        else:
            h = x
        if filtered and (snap.known(h.key) or h.key in seen):
            continue
        if filtered and h.key in by_key:                   # merge supporting paths
            old = pool[by_key[h.key]]
            if h.supports[0] not in old.supports:
                pool[by_key[h.key]] = Hypothesis(**{**asdict(old), "key": old.key,
                                                    "assumptions": old.assumptions,
                                                    "supports": old.supports + h.supports,
                                                    "rank_score": max(old.rank_score, h.rank_score)})
            continue
        by_key[h.key] = len(pool)
        pool.append(h)
    ledger.cursor = search.pos
    ledger.examined += used
    ledger.work += used + len(pool)
    if gen in _GEN_TEMPLATES:
        pool.sort(key=lambda h: (-h.rank_score, h.key))
        ledger.work += len(pool)
    out, rest = pool[:k], pool[k:]
    ledger.pool = [_h_json(h) for h in rest[:POOL_CAP]]
    for h in out:
        ledger.proposed.append(list(h.key))
    return out


# ---- evaluation (hidden truth) ----------------------------------------------------------

def is_true(h: Hypothesis, truth: Truth) -> bool:
    if h.key[0] == "effect":
        _, a, c, sign, ctx = h.key
        return true_effect(truth.graphs[ctx], a, c) == sign
    _, a, b, cp, cn = h.key
    return true_effect(truth.graphs[cp], a, b) == 1 and true_effect(truth.graphs[cn], a, b) == -1


def reachable(snap: MemorySnapshot, truth: Truth, templates=TEMPLATES) -> set:
    return {h.key for h in template_stream(snap, templates)
            if h is not None and not snap.known(h.key) and is_true(h, truth)}


@dataclass
class Stats:
    proposed: int = 0
    new_true: int = 0
    new_false: int = 0
    not_new: int = 0
    examined: int = 0
    work: int = 0
    by_template: dict = field(default_factory=dict)        # primary template -> [proposed, true]
    multi_support: int = 0
    scored: list = field(default_factory=list)              # [rank_score, true] of new claims


def run_generator(gen: str, seed: int, condition: str = "base", ticks: int = 20, k: int = 2,
                  compute: int = 20, ledger_path: str | None = None, reload_every: int = 0,
                  world=None) -> tuple[Stats, Ledger, list[Hypothesis]]:
    snap, truth = world or make_world(seed, condition)
    bind = binding_for(gen, snap, k, compute)
    ledger, search = Ledger(bind), Search(gen, snap, seed)
    st, out, before = Stats(), [], set()
    store = LedgerStore(ledger_path) if ledger_path else None
    if store:
        store.__enter__()
    try:
        for t in range(ticks):
            if store and reload_every and t and t % reload_every == 0:
                store.save(ledger)
                ledger = store.load(bind)
                search = Search(gen, snap, seed, ledger.cursor)
            for h in generate(gen, snap, ledger, search, k, compute):
                st.proposed += 1
                if snap.known(h.key) or h.key in before:
                    st.not_new += 1
                else:
                    ok = is_true(h, truth)
                    st.new_true += ok
                    st.new_false += not ok
                    st.scored.append([h.rank_score, ok])
                    row = st.by_template.setdefault(h.template, [0, 0])
                    row[0] += 1
                    row[1] += ok
                    st.multi_support += len({t for t, _ in h.supports}) > 1
                before.add(h.key)
                out.append(h)
    finally:
        if store:
            store.__exit__()
    st.examined, st.work = ledger.examined, ledger.work
    return st, ledger, out


def auc(scored: list) -> float | None:
    pos = [s for s, ok in scored if ok]
    neg = [s for s, ok in scored if not ok]
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def _ci(xs):
    rng = random.Random(0)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(2000))
    return [round(statistics.fmean(xs), 2), round(ms[50], 2), round(ms[1949], 2)]


def run(seeds=range(3000, 3020), ticks: int = 20, k: int = 2, compute: int = 20) -> dict:
    """v2 fixture and metrics were fixed before the first run on seeds 3000-3019
    (1000-1019 were development seeds of v1, 2000-2019 its reporting seeds)."""
    seeds = list(seeds)
    out: dict = {"seeds": [seeds[0], seeds[-1]], "ticks": ticks, "k": k, "compute": compute,
                 "gen_version": GEN_VERSION, "conditions": {}}
    for cond in CONDITIONS:
        worlds = {s: make_world(s, cond) for s in seeds}
        per = {g: [run_generator(g, s, cond, ticks, k, compute, world=worlds[s])[0] for s in seeds]
               for g in GENERATORS}
        rows = {}
        for g, rs in per.items():
            aucs = [a for a in (auc(r.scored) for r in rs) if a is not None]
            tmpl = {}
            for r in rs:
                for t, (p, ok) in r.by_template.items():
                    tmpl.setdefault(t, [0, 0])
                    tmpl[t][0] += p
                    tmpl[t][1] += ok
            rows[g] = {"proposed": round(statistics.fmean(r.proposed for r in rs), 1),
                       "new_true": round(statistics.fmean(r.new_true for r in rs), 2),
                       "new_false": round(statistics.fmean(r.new_false for r in rs), 2),
                       "not_new": round(statistics.fmean(r.not_new for r in rs), 2),
                       "precision": round(statistics.fmean(r.new_true / r.proposed if r.proposed else 0
                                                           for r in rs), 3),
                       "rank_auc": round(statistics.fmean(aucs), 3) if aucs else None,
                       "work": round(statistics.fmean(r.work for r in rs), 1),
                       "multi_support": round(statistics.fmean(r.multi_support for r in rs), 2),
                       "by_template_total": {t: {"proposed": v[0], "true": v[1]} for t, v in tmpl.items()}}
        reach = [len(reachable(*worlds[s])) for s in seeds]
        union = []
        for i, s in enumerate(seeds):
            keys = set()
            for g in GENERATORS:
                _, _, hs = run_generator(g, s, cond, ticks, k, compute, world=worlds[s])
                keys |= {h.key for h in hs if not worlds[s][0].known(h.key) and is_true(h, worlds[s][1])}
            union.append(len(keys))
        out["conditions"][cond] = {
            "generators": rows,
            "template_reachable_true": round(statistics.fmean(reach), 1),
            "union_new_true_all_methods": round(statistics.fmean(union), 1),
            "bounded_minus_two_hop_new_true": _ci([a.new_true - b.new_true
                                                   for a, b in zip(per["bounded"], per["two_hop"])]),
            "bounded_minus_pairwise_filtered_new_true": _ci(
                [a.new_true - b.new_true for a, b in zip(per["bounded"], per["pairwise_filtered"])]),
            "bounded_minus_pairwise_filtered_new_false": _ci(
                [a.new_false - b.new_false for a, b in zip(per["bounded"], per["pairwise_filtered"])]),
        }
    return out
