"""P3: offline recombination of typed evidence into new falsifiable hypotheses.

Unlike the P0 tag-pairing toy (``recombination.py``) and P2 scheduling
(``gbc.py``), a generator here combines two stored evidence items into a
**new** typed claim that is not already in memory, together with an
alternative explanation, a discriminating test, provenance and an explicit
confidence. Nothing is executed; candidates are proposals only. No model is
used: the templates are deterministic relation rules.

World (synthetic, seeded): variables ``v00..``, three contexts. In each
context a hidden signed DAG holds; part of it is shared across contexts and
part differs (so some effects flip sign by context). Memory holds:

- observations: a direct signed relation ``a -> b`` seen in one context,
  with a source id and a strength (some are distractors: spurious edge or
  wrong sign);
- failed hypotheses: effects that were tested in one context and were
  absent there;
- contradictions: the same relation observed with opposite signs in two
  contexts.

Templates (``bounded`` generator):

- ``chain``: ``a -> b`` and ``b -> c`` in the same context ⇒ new effect
  ``a -> c`` with the product sign. Alternative: a common cause of ``a``
  and ``c``. Discriminator: hold ``b`` fixed and look for a residual effect.
- ``rescue``: a failed ``a -> c`` in context X plus a chain ``a -> b -> c``
  in context Y ⇒ the effect holds in Y only. Alternative: the chain is
  spurious in Y. Discriminator: test ``a -> c`` in Y with X as control.
- ``moderation``: a contradiction on ``a -> b`` between X and Y ⇒ context
  moderates the sign. Alternative: one observation is wrong. Discriminator:
  measure ``a -> b`` in both contexts with the same protocol.

Baselines at the same candidate and compute budget:

- ``none``: proposes nothing.
- ``retrieval``: re-proposes stored observations (never new).
- ``pairwise``: any two observations sharing a variable ⇒ a relation
  between the other two endpoints, no context or direction check, no
  dedup against memory (a simple co-occurrence rule).
- ``bounded``: the three templates with context compatibility, direction,
  dedup against memory, earlier proposals and known failures, source
  independence and a confidence ranking.

Adjudication uses the hidden graphs (separate in code, same author): a
candidate counts as **useful** when it is new (not in memory, not already
proposed) and true in the hidden world. Confidence is scored with the
Brier score. The fixture is self-designed: the templates encode the same
causal semantics the world was generated with, so a win for ``bounded``
mainly shows the contract and controls work.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import statistics
import tempfile
from dataclasses import asdict, dataclass, field

CONTEXTS = ("ctxA", "ctxB", "ctxC")
GENERATORS = ("none", "retrieval", "pairwise", "bounded")
CONDITIONS = ("base", "sparse", "distractors", "incompatible", "no_valid")


# ---- world and memory ----------------------------------------------------------------

@dataclass(frozen=True)
class Observation:
    id: str
    a: str
    b: str
    sign: int
    ctx: str
    source: str
    strength: float


@dataclass(frozen=True)
class Failed:
    id: str
    a: str
    c: str
    sign: int
    ctx: str


@dataclass(frozen=True)
class Contradiction:
    id: str
    a: str
    b: str
    ctx_pos: str
    ctx_neg: str
    refs: tuple[str, str]


@dataclass
class World:
    graphs: dict[str, dict[tuple[str, str], int]]       # hidden: ctx -> {(a, b): sign}
    observations: list[Observation]
    failed: list[Failed]
    contradictions: list[Contradiction]

    def memory_keys(self) -> set[tuple]:
        keys = {("effect", o.a, o.b, o.sign, o.ctx) for o in self.observations}
        keys |= {("effect", f.a, f.c, f.sign, f.ctx) for f in self.failed}
        keys |= {("moderation", c.a, c.b, c.ctx_pos, c.ctx_neg) for c in self.contradictions}
        return keys


def true_effect(graph: dict[tuple[str, str], int], a: str, c: str, max_len: int = 3) -> int:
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


def make_world(seed: int, condition: str = "base", n_vars: int = 30) -> World:
    if condition not in CONDITIONS:
        raise ValueError(condition)
    rng = random.Random(f"{condition}:{seed}")
    vs = [f"v{i:02d}" for i in range(n_vars)]
    p_edge = 0.04 if condition == "sparse" else 0.1
    graphs: dict[str, dict] = {c: {} for c in CONTEXTS}
    if condition == "no_valid":
        # sources -> sinks only: no chains, no shared mediators, nothing new to infer
        src, snk = vs[: n_vars // 2], vs[n_vars // 2:]
        pairs = list(zip(src, snk))
        for a, b in pairs:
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
                        graphs[c][(vs[i], vs[j])] = s if rng.random() > 0.15 else -s   # moderation
                    elif rng.random() < 0.4:
                        graphs[c][(vs[i], vs[j])] = rng.choice([1, -1])
    obs: list[Observation] = []
    distract = 0.3 if condition == "distractors" else 0.05
    n = 0
    home = {v: rng.choice(CONTEXTS) for v in vs}           # used by "incompatible"
    for c in CONTEXTS:
        for (a, b), s in sorted(graphs[c].items()):
            if condition == "incompatible" and c != home[a]:
                continue                                   # each source variable seen in one context
            if rng.random() < 0.55:
                n += 1
                sign = s
                if rng.random() < distract:
                    sign = -s                              # wrong sign
                obs.append(Observation(f"o{n:03d}", a, b, sign, c, f"s{rng.randrange(5)}",
                                       round(rng.uniform(0.5, 1.0), 2)))
    for _ in range(int(len(obs) * distract)):              # spurious edges
        a, b = sorted(rng.sample(vs, 2))
        c = rng.choice(CONTEXTS)
        if (a, b) not in graphs[c]:
            n += 1
            obs.append(Observation(f"o{n:03d}", a, b, rng.choice([1, -1]), c, f"s{rng.randrange(5)}",
                                   round(rng.uniform(0.5, 1.0), 2)))
    failed: list[Failed] = []
    if condition != "no_valid":
        for k in range(6):
            a, c2 = sorted(rng.sample(vs, 2))
            ctx = rng.choice(CONTEXTS)
            if true_effect(graphs[ctx], a, c2) == 0:
                failed.append(Failed(f"f{k}", a, c2, rng.choice([1, -1]), ctx))
    contra: list[Contradiction] = []
    by_rel: dict[tuple, list[Observation]] = {}
    for o in obs:
        by_rel.setdefault((o.a, o.b), []).append(o)
    k = 0
    for (a, b), os_ in sorted(by_rel.items()):
        pos = [o for o in os_ if o.sign > 0]
        neg = [o for o in os_ if o.sign < 0]
        for p in pos:
            for q in neg:
                if p.ctx != q.ctx:
                    k += 1
                    contra.append(Contradiction(f"x{k}", a, b, p.ctx, q.ctx, (p.id, q.id)))
    return World(graphs, obs, failed, contra)


# ---- candidates ---------------------------------------------------------------------

@dataclass(frozen=True)
class Hypothesis:
    key: tuple                 # canonical claim
    statement: str
    alternative: str
    discriminator: str
    provenance: tuple[str, ...]
    template: str
    confidence: float          # explicit uncertainty in [0, 1]


def _effect(a: str, c: str, sign: int, ctx: str, refs, template: str, conf: float,
            alt: str, test: str) -> Hypothesis:
    word = "increases" if sign > 0 else "decreases"
    return Hypothesis(("effect", a, c, sign, ctx), f"In {ctx}, {a} {word} {c}.", alt, test,
                      tuple(refs), template, round(min(1.0, max(0.0, conf)), 3))


def bounded_pairs(w: World):
    """Template applications in a deterministic order (the bounded generator's search)."""
    out_by = {}
    for o in w.observations:
        out_by.setdefault((o.a, o.ctx), []).append(o)
    for o1 in sorted(w.observations, key=lambda o: o.id):            # chain
        for o2 in sorted(out_by.get((o1.b, o1.ctx), []), key=lambda o: o.id):
            if o2.b == o1.a:
                continue
            conf = 0.5 * o1.strength * o2.strength * (0.7 if o1.source == o2.source else 1.0) + 0.2
            yield _effect(o1.a, o2.b, o1.sign * o2.sign, o1.ctx, (o1.id, o2.id), "chain", conf,
                          f"a common cause of {o1.a} and {o2.b}",
                          f"hold {o1.b} fixed in {o1.ctx}; a residual {o1.a}->{o2.b} effect "
                          f"means a second path, none supports the chain")
    for f in w.failed:                                                 # rescue
        for o1 in w.observations:
            if o1.a != f.a or o1.ctx == f.ctx:
                continue
            for o2 in out_by.get((o1.b, o1.ctx), []):
                if o2.b == f.c:
                    conf = 0.4 * o1.strength * o2.strength + 0.15
                    yield _effect(f.a, f.c, o1.sign * o2.sign, o1.ctx, (f.id, o1.id, o2.id),
                                  "rescue", conf, f"the chain in {o1.ctx} is spurious",
                                  f"test {f.a}->{f.c} in {o1.ctx} with {f.ctx} as control")
    for c in w.contradictions:                                         # moderation
        yield Hypothesis(("moderation", c.a, c.b, c.ctx_pos, c.ctx_neg),
                         f"The sign of {c.a}->{c.b} depends on context: + in {c.ctx_pos}, "
                         f"- in {c.ctx_neg}.", "one of the two observations is wrong",
                         f"measure {c.a}->{c.b} in {c.ctx_pos} and {c.ctx_neg} with one protocol",
                         (c.id, *c.refs), "moderation", 0.45)


def pairwise_pairs(w: World, rng: random.Random):
    """Co-occurrence rule: any two observations sharing a variable."""
    obs = w.observations[:]
    rng.shuffle(obs)
    for o1, o2 in itertools.combinations(obs, 2):
        shared = {o1.a, o1.b} & {o2.a, o2.b}
        if not shared:
            yield None                                                 # examined, no output
            continue
        v = sorted(shared)[0]
        x = o1.b if o1.a == v else o1.a
        y = o2.b if o2.a == v else o2.a
        if x == y:
            yield None
            continue
        yield _effect(x, y, o1.sign * o2.sign, o1.ctx, (o1.id, o2.id), "pairwise",
                      0.5, "coincidence", f"measure {x}->{y} in {o1.ctx}")


def retrieval_pairs(w: World, rng: random.Random):
    obs = w.observations[:]
    rng.shuffle(obs)
    for o in obs:
        yield _effect(o.a, o.b, o.sign, o.ctx, (o.id,), "retrieval", 0.5,
                      "measurement error", f"repeat the measurement of {o.a}->{o.b} in {o.ctx}")


POOL_CAP = 200


def _h_to_json(h: Hypothesis) -> dict:
    d = asdict(h)
    d["key"], d["provenance"] = list(h.key), list(h.provenance)
    return d


def _h_from_json(d: dict) -> Hypothesis:
    return Hypothesis(**{**d, "key": tuple(d["key"]), "provenance": tuple(d["provenance"])})


@dataclass
class Ledger:
    """Durable generator state: proposed claims, pending pool, search cursor."""

    proposed: list[list] = field(default_factory=list)
    pool: list[dict] = field(default_factory=list)
    cursor: int = 0
    examined: int = 0
    tick: int = 0

    def save(self, path: str) -> None:
        d = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(prefix=".ledger.tmp.", dir=d)
        with os.fdopen(fd, "w") as f:
            json.dump(asdict(self), f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "Ledger":
        with open(path) as f:
            d = json.load(f)
        if set(d) != {"proposed", "pool", "cursor", "examined", "tick"}:
            raise ValueError("ledger keys mismatch")
        return cls(**d)


def _stream(gen: str, w: World, seed: int) -> list:
    rng = random.Random(f"{gen}:{seed}")
    if gen == "bounded":
        return list(bounded_pairs(w))
    if gen == "pairwise":
        return list(pairwise_pairs(w, rng))
    return list(retrieval_pairs(w, rng))


def generate(gen: str, w: World, ledger: Ledger, k: int, compute: int, seed: int,
             stream: list | None = None) -> list[Hypothesis]:
    """One tick: examine at most ``compute`` template applications (or pairs)
    from the search cursor, keep what passes the generator's filters in a
    pool, and propose at most ``k``. Baselines cycle through their stream
    again once exhausted (they have no memory of what was found)."""
    if gen not in GENERATORS:
        raise ValueError(gen)
    ledger.tick += 1
    if gen == "none":
        return []
    stream = stream if stream is not None else _stream(gen, w, seed)
    n = len(stream)
    seen = {tuple(x) for x in ledger.proposed}
    pooled = {tuple(d["key"]) for d in ledger.pool}
    memory = w.memory_keys()
    failed_keys = {("effect", f.a, f.c, f.sign, f.ctx) for f in w.failed}
    used = 0
    while used < compute and n:
        if gen == "bounded" and ledger.cursor >= n:
            break                                      # exhausted: nothing new left to examine
        h = stream[ledger.cursor % n]
        ledger.cursor += 1
        used += 1
        if h is None:
            continue
        if gen == "bounded" and (h.key in memory or h.key in seen or h.key in failed_keys
                                 or h.key in pooled):
            continue
        pooled.add(h.key)
        ledger.pool.append(_h_to_json(h))
    ledger.examined += used
    pool = [_h_from_json(d) for d in ledger.pool]
    if gen == "bounded":
        pool.sort(key=lambda h: (-h.confidence, h.key))
    out, rest = pool[:k], pool[k:]
    ledger.pool = [_h_to_json(h) for h in rest[:POOL_CAP]]
    for h in out:
        ledger.proposed.append(list(h.key))
    return out


def adjudicate(h: Hypothesis, w: World, proposed_before: set) -> str:
    """useful | not_new | false. Same-author judge with the hidden graphs."""
    if h.key in w.memory_keys() or h.key in proposed_before:
        return "not_new"
    if h.key[0] == "effect":
        _, a, c, sign, ctx = h.key
        return "useful" if true_effect(w.graphs[ctx], a, c) == sign else "false"
    _, a, b, cp, cn = h.key
    gp, gn = w.graphs[cp].get((a, b)), w.graphs[cn].get((a, b))
    return "useful" if gp == 1 and gn == -1 else "false"


@dataclass
class Stats:
    proposed: int = 0
    useful: int = 0
    false: int = 0
    not_new: int = 0
    examined: int = 0
    brier: float = 0.0
    opportunities: int = 0


def opportunities(w: World) -> int:
    """New true claims reachable by the three templates (upper bound for bounded)."""
    mem = w.memory_keys()
    return len({h.key for h in bounded_pairs(w)
                if h.key not in mem and adjudicate(h, w, set()) == "useful"})


def run_generator(gen: str, seed: int, condition: str = "base", ticks: int = 20, k: int = 2,
                  compute: int = 20, ledger_path: str | None = None, restart_every: int = 0,
                  world: World | None = None) -> tuple[Stats, Ledger, list[Hypothesis]]:
    w = world or make_world(seed, condition)
    ledger, st, out = Ledger(), Stats(opportunities=opportunities(w)), []
    before: set = set()
    sq = []
    stream = _stream(gen, w, seed) if gen != "none" else []
    for t in range(ticks):
        if restart_every and ledger_path and t and t % restart_every == 0:
            ledger.save(ledger_path)
            ledger = Ledger.load(ledger_path)
        for h in generate(gen, w, ledger, k, compute, seed, stream):
            verdict = adjudicate(h, w, before)
            before.add(h.key)
            st.proposed += 1
            setattr(st, verdict, getattr(st, verdict) + 1)
            sq.append((h.confidence - (verdict == "useful")) ** 2)
            out.append(h)
    st.examined = ledger.examined
    st.brier = round(statistics.fmean(sq), 4) if sq else 0.0
    return st, ledger, out


def _ci(xs):
    rng = random.Random(0)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(2000))
    return [round(statistics.fmean(xs), 2), round(ms[50], 2), round(ms[1949], 2)]


def run(seeds=range(2000, 2020), ticks: int = 20, k: int = 2, compute: int = 20) -> dict:
    """Seeds 1000-1019 were used once for development (world was too small:
    15 variables gave about 4 opportunities); world size, budgets and these
    reporting seeds were then fixed before the first run on them."""
    seeds = list(seeds)
    out: dict = {"seeds": [seeds[0], seeds[-1]], "ticks": ticks, "k": k, "compute": compute,
                 "conditions": {}}
    for cond in CONDITIONS:
        per = {g: [run_generator(g, s, cond, ticks, k, compute)[0] for s in seeds] for g in GENERATORS}
        row = {}
        for g, rs in per.items():
            row[g] = {"proposed": round(statistics.fmean(r.proposed for r in rs), 1),
                      "useful": round(statistics.fmean(r.useful for r in rs), 2),
                      "false": round(statistics.fmean(r.false for r in rs), 2),
                      "not_new": round(statistics.fmean(r.not_new for r in rs), 2),
                      "precision": round(statistics.fmean(r.useful / r.proposed if r.proposed else 0
                                                          for r in rs), 3),
                      "brier": round(statistics.fmean(r.brier for r in rs if r.proposed), 3)
                      if any(r.proposed for r in rs) else None,
                      "examined": round(statistics.fmean(r.examined for r in rs), 1)}
        out["conditions"][cond] = {
            "generators": row,
            "opportunities": round(statistics.fmean(r.opportunities for r in per["bounded"]), 1),
            "bounded_minus_pairwise_useful": _ci([a.useful - b.useful
                                                  for a, b in zip(per["bounded"], per["pairwise"])]),
            "bounded_minus_pairwise_false": _ci([a.false - b.false
                                                 for a, b in zip(per["bounded"], per["pairwise"])]),
        }
    return out
