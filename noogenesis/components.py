"""Component contracts, manifests, composition checks and conformance tests.

Noogenesis does not prescribe one cognitive architecture. Adopting hosts
pick components, wire them in their own topology and time scale, and
replace any of them. This module gives them the common ground for that:

- **Records** (schema 1): versioned typed envelopes for ``evidence``,
  ``candidate``, ``outcome`` and ``signal``. Every record carries id,
  producer, time, provenance, a reason code, a cost and a sensitivity
  (propagated as in ``docs/DEVICE-CONTRACT.md``). All text is data.
- **Component manifests**: what a component consumes and produces (record
  kind and schema), its config keys with types and bounds, state and
  restart semantics, resource limits and declared side effects
  (``none`` for everything here). A manifest is a declaration, not a
  security boundary or a permission.
- **Composition manifests**: components plus connections and budgets.
  :func:`check_composition` verifies kinds, schema versions, config,
  budgets and permissions before anything runs.
- **Adapters** wrapping the existing modules (P2 item scheduler, P3
  hypothesis generator, P1 interest state) behind two small protocols:
  generator (evidence -> candidates) and selector (candidates ->
  candidates). Hosts can write their own components to the same protocols.
- :func:`conformance` runs the same checks on any component: valid
  records, budget respected, determinism, no mutation of inputs,
  provenance that resolves, idempotent outcomes, and state round trip
  (stop, reload, continue == uninterrupted).

Nothing here runs a model, a network call or a tool.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import asdict, dataclass, field

from . import gbc, hypotheses, interest

SCHEMA = 1
RECORD_KINDS = ("evidence", "candidate", "outcome", "signal")
SENSITIVITY = ("public", "internal", "restricted")
RESULTS = ("confirmed", "refuted", "inconclusive", "useful", "not_useful")
_ID = re.compile(r"^[A-Za-z0-9_.:#@-]{1,200}$")
_CODE = re.compile(r"^[a-z0-9_]{1,64}$")
MAX_BODY_BYTES = 16 * 1024
MAX_PROVENANCE = 32


# ---- records -------------------------------------------------------------------

@dataclass(frozen=True)
class Record:
    kind: str
    id: str
    producer: str
    at: float
    body: dict
    provenance: tuple[str, ...] = ()
    reason: str = "unspecified"
    cost: dict = field(default_factory=dict)
    sensitivity: str = "internal"
    schema: int = SCHEMA

    def to_dict(self) -> dict:
        d = asdict(self)
        d["provenance"] = list(self.provenance)
        return d


_BODY_REQUIRED = {
    "evidence": {"subject": str, "claim": str},
    "candidate": {"target": str, "claim": str, "test": str},
    "outcome": {"candidate_id": str, "result": str, "evidence_ref": str, "reporter": str},
    "signal": {"topic": str, "value": float},
}


def validate_record(d) -> Record:
    """Parse and validate a record dict. Raises ValueError on anything off."""
    need = {"kind", "id", "producer", "at", "body", "provenance", "reason", "cost",
            "sensitivity", "schema"}
    if not isinstance(d, dict) or set(d) != need:
        raise ValueError("record keys mismatch")
    if d["schema"] != SCHEMA or type(d["schema"]) is not int:
        raise ValueError("unsupported record schema")
    if d["kind"] not in RECORD_KINDS:
        raise ValueError("unknown record kind")
    for k in ("id", "producer"):
        if not isinstance(d[k], str) or not _ID.match(d[k]):
            raise ValueError(f"{k} must be an identifier")
    if not isinstance(d["at"], (int, float)) or isinstance(d["at"], bool) or not math.isfinite(d["at"]):
        raise ValueError("at must be a finite number")
    if not isinstance(d["reason"], str) or not _CODE.match(d["reason"]):
        raise ValueError("reason must be a lower-case code")
    if d["sensitivity"] not in SENSITIVITY:
        raise ValueError("invalid sensitivity")
    if not isinstance(d["provenance"], list) or len(d["provenance"]) > MAX_PROVENANCE or \
            not all(isinstance(p, str) and _ID.match(p) for p in d["provenance"]):
        raise ValueError("invalid provenance")
    if not isinstance(d["cost"], dict) or not all(
            isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v) and v >= 0 for k, v in d["cost"].items()):
        raise ValueError("invalid cost")
    body = d["body"]
    if not isinstance(body, dict) or len(json.dumps(body)) > MAX_BODY_BYTES:
        raise ValueError("body must be an object under the size cap")
    for k, t in _BODY_REQUIRED[d["kind"]].items():
        v = body.get(k)
        ok = (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)) \
            if t is float else isinstance(v, t) and bool(v)
        if not ok:
            raise ValueError(f"{d['kind']} body needs {k}")
    if d["kind"] == "outcome" and body["result"] not in RESULTS:
        raise ValueError("unknown outcome result")
    return Record(d["kind"], d["id"], d["producer"], d["at"], dict(body),
                  tuple(d["provenance"]), d["reason"], dict(d["cost"]), d["sensitivity"], d["schema"])


def most_restrictive(levels) -> str:
    levels = list(levels) or ["public"]
    return max(levels, key=SENSITIVITY.index)


# ---- manifests -------------------------------------------------------------------

@dataclass(frozen=True)
class Manifest:
    name: str
    version: str
    role: str                      # generator | selector
    consumes: tuple[str, ...]      # record kinds (schema SCHEMA)
    produces: tuple[str, ...]
    config: dict                   # key -> [type, min, max]
    state: str                     # "none" | "durable" (state() / load() round trip)
    restart: str                   # what a reload preserves
    max_work_per_tick: int
    side_effects: str = "none"
    permissions: tuple[str, ...] = ()
    schema: int = SCHEMA

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("consumes", "produces", "permissions"):
            d[k] = list(d[k])
        return d


def validate_manifest(d) -> Manifest:
    need = {f for f in Manifest.__dataclass_fields__}
    if not isinstance(d, dict) or set(d) != need or d["schema"] != SCHEMA:
        raise ValueError("manifest keys or schema mismatch")
    if d["role"] not in ("generator", "selector"):
        raise ValueError("role must be generator or selector")
    if not re.match(r"^\d+\.\d+\.\d+$", str(d["version"])):
        raise ValueError("version must be semantic")
    for k in ("consumes", "produces"):
        if not d[k] or any(x not in RECORD_KINDS for x in d[k]):
            raise ValueError(f"invalid {k}")
    if d["side_effects"] != "none":
        raise ValueError("components in this repository declare no side effects")
    if d["state"] not in ("none", "durable"):
        raise ValueError("state must be none or durable")
    for key, spec in d["config"].items():
        if not (isinstance(spec, list) and len(spec) == 3 and spec[0] in ("int", "float", "str")):
            raise ValueError(f"invalid config spec for {key}")
    if type(d["max_work_per_tick"]) is not int or d["max_work_per_tick"] <= 0:
        raise ValueError("max_work_per_tick must be a positive int")
    return Manifest(d["name"], d["version"], d["role"], tuple(d["consumes"]), tuple(d["produces"]),
                    dict(d["config"]), d["state"], d["restart"], d["max_work_per_tick"],
                    d["side_effects"], tuple(d["permissions"]), d["schema"])


def check_config(m: Manifest, cfg: dict) -> None:
    for k, v in cfg.items():
        if k not in m.config:
            raise ValueError(f"{m.name}: unknown config key {k}")
        t, lo, hi = m.config[k]
        ok = {"int": type(v) is int, "float": isinstance(v, (int, float)) and not isinstance(v, bool),
              "str": isinstance(v, str)}[t]
        if not ok or (t != "str" and not lo <= v <= hi) or (t == "str" and v not in lo):
            raise ValueError(f"{m.name}: config {k}={v!r} outside {m.config[k]}")


# ---- component protocols and adapters --------------------------------------------------

class Component:
    """Generator: ``propose(evidence, budget, tick)``. Selector:
    ``select(candidates, budget, tick)``. Both: ``observe(outcome)``,
    ``state()``, ``load(state)``."""

    manifest: Manifest

    def observe(self, outcome: Record) -> str:
        return "ignored"

    def state(self) -> dict:
        return {}

    def load(self, state: dict) -> None:
        pass


def _relations(evidence: list[Record]) -> hypotheses.MemorySnapshot:
    obs, nulls = [], []
    for r in evidence:
        b = r.body
        if b.get("type") == "relation":
            obs.append(hypotheses.Observation(r.id, b["a"], b["b"], int(b["sign"]), b["ctx"],
                                              b.get("source", r.producer), float(b.get("strength", 0.5))))
        elif b.get("type") == "null_result":
            nulls.append(hypotheses.NullResult(r.id, b["a"], b["c"], b["ctx"]))
    return hypotheses.MemorySnapshot(tuple(obs), tuple(nulls))


class HypothesisGenerator(Component):
    """P3 templates behind the generator protocol (evidence: relation / null_result)."""

    def __init__(self, gen: str = "two_hop", compute: int = 20) -> None:
        if gen not in ("two_hop", "bounded", "pairwise_filtered"):
            raise ValueError(gen)
        self.gen, self.compute = gen, compute
        self.manifest = MANIFESTS[f"p3.{gen}"]
        self._snap_hash, self._ledger, self._search = None, None, None

    def _sync(self, snap, budget):
        h = snap.hash()
        if h != self._snap_hash or self._ledger is None:
            proposed = self._ledger.proposed if self._ledger else []
            self._ledger = hypotheses.Ledger(hypotheses.binding_for(self.gen, snap, budget, self.compute),
                                             proposed=list(proposed))
            self._search = hypotheses.Search(self.gen, snap, 0)
            self._snap_hash = h

    def propose(self, evidence: list[Record], budget: int, tick: int) -> list[Record]:
        snap = _relations(evidence)
        self._sync(snap, budget)
        self._ensure_search(snap)
        before = self._ledger.work
        hs = hypotheses.generate(self.gen, snap, self._ledger, self._search, budget, self.compute)
        work = self._ledger.work - before
        sens = most_restrictive(r.sensitivity for r in evidence)
        return [Record("candidate", f"{self.manifest.name}:{tick}:{i}", self.manifest.name, tick,
                       {"target": f"{h.key[1]}->{h.key[2]}@{h.key[-1]}", "claim": h.claim,
                        "test": h.test_protocol, "key": list(h.key), "alternative": h.alternative,
                        "assumptions": list(h.assumptions), "rank_score": h.rank_score,
                        "topic": h.key[1]},
                       tuple(p for p in h.provenance if _ID.match(p)), h.template,
                       {"work": work / max(1, len(hs))}, sens) for i, h in enumerate(hs)]

    def state(self) -> dict:
        return {"snapshot": self._snap_hash,
                "ledger": self._ledger.to_dict() if self._ledger else None}

    def load(self, state: dict) -> None:
        if state.get("ledger") is None:
            self._snap_hash, self._ledger, self._search = None, None, None
            return
        self._ledger = hypotheses.Ledger.from_dict(copy.deepcopy(state["ledger"]),
                                                   state["ledger"]["binding"])
        self._snap_hash = state["snapshot"]
        self._search = None                    # rebuilt from the cursor on the next propose

    def _ensure_search(self, snap):
        if self._search is None:
            self._search = hypotheses.Search(self.gen, snap, 0, self._ledger.cursor)


class ItemScheduler(Component):
    """P2 scheduling of stored items behind the generator protocol
    (evidence: item records with kind question / contradiction / failed_hypothesis)."""

    def __init__(self, gen: str = "periodic_hashed", k: int = 2) -> None:
        if gen not in ("periodic_hashed", "eligible_random", "gbc"):
            raise ValueError(gen)
        self.gen, self.cfg = gen, gbc.GenConfig(k=k)
        self.manifest = MANIFESTS[f"p2.{gen}"]
        self.mem, self.ledger = gbc.Memory(), gbc.Ledger(run_id="sched")

    def propose(self, evidence: list[Record], budget: int, tick: int) -> list[Record]:
        for r in evidence:
            b = r.body
            if b.get("type") != "item":
                continue
            iid = re.sub(r"[^A-Za-z0-9_.-]", "_", r.id)[:96]
            refs = tuple(r.provenance[:2]) if b["item_kind"] == "contradiction" \
                else tuple(r.provenance[:16])
            self.mem.add(gbc.MemoryItem(iid, b["item_kind"], b["subject"], b["claim"],
                                        int(b.get("created_at", 0)), refs,
                                        int(b.get("after_tick", 0)),
                                        bool(b.get("needs_new_evidence", False)),
                                        int(b.get("stale_after", 0)), int(b.get("revision", 1))))
        cfg = gbc.GenConfig(**{**asdict(self.cfg), "k": budget}) if budget != self.cfg.k else self.cfg
        cost = gbc.TickCost()
        cs = gbc.step(self.gen, self.mem, self.ledger, cfg, tick, 0, None, cost)
        sens = most_restrictive(r.sensitivity for r in evidence)
        return [Record("candidate", c.attempt_id.replace(":", "@"), self.manifest.name, tick,
                       {"target": c.item_id, "claim": c.spec, "test": f"re-examine {c.kind}",
                        "attempt_id": c.attempt_id, "topic": c.topic},
                       tuple(p for p in c.provenance if _ID.match(p))[:MAX_PROVENANCE], c.reason,
                       {"work": cost.work / max(1, len(cs))}, sens) for c in cs]

    def observe(self, outcome: Record) -> str:
        b = outcome.body
        aid = b["candidate_id"].replace("@", ":")
        return self.ledger.record_result(gbc.VerifiedResult(
            aid, b["result"] in ("useful", "confirmed"), b["evidence_ref"], b["reporter"],
            int(outcome.at), resolves_item=b["result"] in ("useful", "confirmed")),
            int(outcome.at), self.mem)

    def state(self) -> dict:
        return {"memory": self.mem.to_dict(), "ledger": self.ledger.to_dict()}

    def load(self, state: dict) -> None:
        self.mem = gbc.Memory.from_dict(copy.deepcopy(state["memory"]))
        self.ledger = gbc.Ledger.from_dict(copy.deepcopy(state["ledger"]), self.mem)


class InterestSelector(Component):
    """P1 interest state behind the selector protocol: orders candidates by
    the decayed interest of their topic, learned from verified outcomes."""

    def __init__(self, reporters=("evaluator",), half_life: float = 40.0) -> None:
        self.cfg = interest.Config(half_life=half_life, trusted_reporters=tuple(reporters),
                                   reorder_window=1000.0, replay_horizon=1000.0)
        self.manifest = MANIFESTS["p1.interest_selector"]
        self.st = interest.InterestState("selector", self.cfg)
        self._topics: dict[str, str] = {}

    def select(self, candidates: list[Record], budget: int, tick: int) -> list[Record]:
        for c in candidates:
            self._topics[c.id] = c.body.get("topic", c.body["target"])
        ranked = sorted(candidates, key=lambda c: (-self.st.weight(self._topics[c.id], tick), c.id))
        return ranked[:budget]

    def observe(self, outcome: Record) -> str:
        b = outcome.body
        topic = self._topics.get(b["candidate_id"])
        if topic is None:
            return "unknown_candidate"
        res = {"useful": "confirmed", "not_useful": "refuted"}.get(b["result"], b["result"])
        return self.st.apply(interest.Outcome(("outcome", outcome.id), topic, float(outcome.at),
                                              "processed", res, b["reporter"], b["evidence_ref"]))

    def state(self) -> dict:
        return {"interest": self.st.to_dict(), "topics": dict(self._topics)}

    def load(self, state: dict) -> None:
        self.st = interest.InterestState.from_dict(copy.deepcopy(state["interest"]), "selector", self.cfg)
        self._topics = dict(state["topics"])


def _m(name, role, consumes, produces, config, state, restart, work) -> Manifest:
    return Manifest(name, "1.0.0", role, consumes, produces, config, state, restart, work)


MANIFESTS: dict[str, Manifest] = {
    **{f"p3.{g}": _m(f"p3.{g}", "generator", ("evidence",), ("candidate",),
                     {"compute": ["int", 1, 10_000]}, "durable",
                     "proposed claims and search cursor; the pool is kept", 50_000)
       for g in ("two_hop", "bounded", "pairwise_filtered")},
    **{f"p2.{g}": _m(f"p2.{g}", "generator", ("evidence", "outcome"), ("candidate",),
                     {"k": ["int", 0, 1000]}, "durable",
                     "memory, attempts, cooldowns and suppression", 1_000_000)
       for g in ("periodic_hashed", "eligible_random", "gbc")},
    "p1.interest_selector": _m("p1.interest_selector", "selector", ("candidate", "outcome"),
                               ("candidate",), {"half_life": ["float", 1.0, 1e6]}, "durable",
                               "topic weights, outcome identities and clock", 10_000),
}


# ---- compositions ------------------------------------------------------------------

def check_composition(d) -> dict:
    """Validate a composition manifest. Returns a report; raises ValueError."""
    if not isinstance(d, dict) or set(d) != {"schema", "name", "components", "connections",
                                             "budgets", "permissions"} or d["schema"] != SCHEMA:
        raise ValueError("composition keys or schema mismatch")
    if d["permissions"] != []:
        raise ValueError("compositions in this repository request no permissions")
    comps = {}
    for c in d["components"]:
        if set(c) != {"id", "manifest", "config"} or c["manifest"] not in MANIFESTS:
            raise ValueError(f"unknown component {c!r}")
        if c["id"] in comps:
            raise ValueError(f"duplicate component id {c['id']}")
        check_config(MANIFESTS[c["manifest"]], c["config"])
        comps[c["id"]] = MANIFESTS[c["manifest"]]
    for e in d["connections"]:
        src, dst, kind = e["from"], e["to"], e["kind"]
        if dst not in comps or (src != "host" and src not in comps):
            raise ValueError(f"connection to or from an unknown component: {e}")
        if src != "host" and kind not in comps[src].produces:
            raise ValueError(f"{src} does not produce {kind}")
        if kind not in comps[dst].consumes:
            raise ValueError(f"{dst} does not consume {kind}")
    b = d["budgets"]
    if set(b) != {"candidates_per_tick", "max_work_per_tick"}:
        raise ValueError("budgets need candidates_per_tick and max_work_per_tick")
    declared = sum(m.max_work_per_tick for m in comps.values())
    return {"components": len(comps), "connections": len(d["connections"]),
            "declared_work_ceiling": declared,
            "within_budget": declared <= b["max_work_per_tick"],
            "side_effects": sorted({m.side_effects for m in comps.values()})}


# ---- conformance -------------------------------------------------------------------

def _rel(i, a, b, sign, ctx, sens="internal"):
    return validate_record({"kind": "evidence", "id": f"ev{i}", "producer": "host", "at": 0,
                            "body": {"type": "relation", "subject": a, "claim": f"{a} affects {b}",
                                     "a": a, "b": b, "sign": sign, "ctx": ctx, "strength": 0.8},
                            "provenance": [], "reason": "observed", "cost": {},
                            "sensitivity": sens, "schema": SCHEMA})


def sample_evidence(role_hint: str) -> list[Record]:
    if role_hint.startswith("p2."):
        out = []
        for i, (k, extra) in enumerate([("contradiction", {}), ("failed_hypothesis", {"after_tick": 2}),
                                        ("question", {"stale_after": 3})] * 3):
            out.append(validate_record({
                "kind": "evidence", "id": f"item{i}", "producer": "host", "at": 0,
                "body": {"type": "item", "item_kind": k, "subject": f"topic{i % 2}",
                         "claim": f"stored {k} {i}", "created_at": -1, **extra},
                "provenance": [f"ref{i}a", f"ref{i}b"], "reason": "stored", "cost": {},
                "sensitivity": "restricted" if i == 4 else "internal", "schema": SCHEMA}))
        return out
    return [_rel(1, "a", "b", 1, "ctxA"), _rel(2, "b", "c", -1, "ctxA"), _rel(3, "c", "d", 1, "ctxA"),
            _rel(4, "b", "e", 1, "ctxA", "restricted"), _rel(5, "x", "y", 1, "ctxB")]


def conformance(factory, ticks: int = 8, budget: int = 2) -> dict:
    """Run the shared checks on a generator component built by ``factory()``.

    Returns {check: True/False}; a host can run this on its own components.
    """
    name = factory().manifest.name
    ev = sample_evidence(name)
    ev_ids = {r.id for r in ev} | {p for r in ev for p in r.provenance}
    snapshot = json.dumps([r.to_dict() for r in ev], sort_keys=True)
    report: dict[str, bool] = {}

    def run(comp, start=0, stop=ticks, outcome=True):
        out = []
        for t in range(start, stop):
            cs = comp.propose(ev, budget, t)
            out.append([c.to_dict() for c in cs])
            if outcome:
                for c in cs:
                    comp.observe(_outcome(c, t + 1))
        return out

    def _outcome(c, t):
        return validate_record({"kind": "outcome", "id": f"out-{c.id}", "producer": "evaluator",
                                "at": t, "body": {"candidate_id": c.body.get("attempt_id", c.id).replace(":", "@"),
                                                  "result": "not_useful", "evidence_ref": f"e-{c.id}",
                                                  "reporter": "adjudicator"},
                                "provenance": [], "reason": "mock_evaluation", "cost": {},
                                "sensitivity": c.sensitivity, "schema": SCHEMA})

    a = run(factory())
    flat = [x for tick in a for x in tick]
    report["records_valid"] = all(validate_record(x) is not None for x in flat)
    report["budget_respected"] = all(len(t) <= budget for t in a)
    report["deterministic"] = a == run(factory())
    report["inputs_not_mutated"] = json.dumps([r.to_dict() for r in ev], sort_keys=True) == snapshot
    report["provenance_resolves"] = all(set(x["provenance"]) <= ev_ids for x in flat)
    report["reason_codes_present"] = all(x["reason"] != "unspecified" for x in flat)
    report["sensitivity_propagated"] = all(
        x["sensitivity"] == most_restrictive(r.sensitivity for r in ev) for x in flat)
    report["cost_reported"] = all("work" in x["cost"] for x in flat)
    report["produces_something"] = bool(flat)
    comp = factory()
    first = run(comp, 0, ticks // 2)
    saved = json.loads(json.dumps(comp.state()))
    comp2 = factory()
    comp2.load(saved)
    if isinstance(comp2, HypothesisGenerator):
        comp2._ensure_search(_relations(ev))
    report["state_round_trip"] = first + run(comp2, ticks // 2, ticks) == a
    if isinstance(comp, ItemScheduler) and flat:
        c = validate_record(flat[0])
        comp3 = factory()
        comp3.propose(ev, budget, 0)
        o = _outcome(c, 1)
        r1, r2 = comp3.observe(o), comp3.observe(o)
        report["outcome_idempotent"] = r1 == "not_useful" and r2 == "duplicate"
    return report


def selector_conformance(factory) -> dict:
    sel = factory()
    cands = []
    for i, topic in enumerate(["t1", "t2", "t1", "t3"]):
        cands.append(validate_record({"kind": "candidate", "id": f"c{i}", "producer": "gen", "at": 0,
                                      "body": {"target": topic, "claim": "x", "test": "y", "topic": topic},
                                      "provenance": [], "reason": "test", "cost": {"work": 1},
                                      "sensitivity": "internal", "schema": SCHEMA}))
    snap = json.dumps([c.to_dict() for c in cands], sort_keys=True)
    out = sel.select(cands, 2, 1)
    rep = {"budget_respected": len(out) <= 2, "subset_of_input": all(c in cands for c in out),
           "inputs_not_mutated": json.dumps([c.to_dict() for c in cands], sort_keys=True) == snap}
    o = validate_record({"kind": "outcome", "id": "o1", "producer": "evaluator", "at": 2,
                         "body": {"candidate_id": "c1", "result": "useful", "evidence_ref": "e1",
                                  "reporter": "evaluator"}, "provenance": [], "reason": "mock",
                         "cost": {}, "sensitivity": "internal", "schema": SCHEMA})
    rep["outcome_applied"] = sel.observe(o) == "applied"
    rep["outcome_idempotent"] = sel.observe(o) == "duplicate"
    rep["learning_changes_order"] = sel.select(cands, 1, 3)[0].body["topic"] == "t2"
    s = json.loads(json.dumps(sel.state()))
    sel2 = factory()
    sel2.load(s)
    rep["state_round_trip"] = [c.id for c in sel2.select(cands, 4, 5)] == [c.id for c in sel.select(cands, 4, 5)]
    untrusted = validate_record({**o.to_dict(), "id": "o2",
                                 "body": {**o.body, "reporter": "someone"}})
    rep["untrusted_outcome_refused"] = sel.observe(untrusted).startswith("quarantined")
    return rep


# ---- optional reference composition ---------------------------------------------------

def reference_loop(seed: int, condition: str = "base", ticks: int = 20, generate_k: int = 6,
                   budget: int = 2, use_selector: bool = True) -> dict:
    """Optional, minimal reference: P3 generator -> (P1 selector) -> mock
    evaluator -> outcome -> selector. Not the canonical architecture."""
    snap, truth = hypotheses.make_world(seed, condition)
    ev = [validate_record({"kind": "evidence", "id": o.id, "producer": "host", "at": 0,
                           "body": {"type": "relation", "subject": o.a, "claim": f"{o.a} -> {o.b}",
                                    "a": o.a, "b": o.b, "sign": o.sign, "ctx": o.ctx,
                                    "source": o.source, "strength": o.strength},
                           "provenance": [], "reason": "observed", "cost": {},
                           "sensitivity": "internal", "schema": SCHEMA}) for o in snap.observations]
    gen, sel = HypothesisGenerator("two_hop"), InterestSelector()
    stats = {"proposed": 0, "true": 0, "false": 0}
    for t in range(ticks):
        cands = gen.propose(ev, generate_k, t)
        chosen = sel.select(cands, budget, t) if use_selector else cands[:budget]
        for c in chosen:
            key = tuple(c.body["key"])
            h = hypotheses.Hypothesis(key, "", "", "", (), "", "", "", "", (("x", ()),), 0.0)
            ok = hypotheses.is_true(h, truth)
            stats["proposed"] += 1
            stats["true" if ok else "false"] += 1
            o = validate_record({"kind": "outcome", "id": f"o-{c.id}", "producer": "evaluator",
                                 "at": t + 1, "body": {"candidate_id": c.id,
                                                       "result": "confirmed" if ok else "refuted",
                                                       "evidence_ref": f"mock:{c.id}",
                                                       "reporter": "evaluator"},
                                 "provenance": [c.id], "reason": "mock_evaluation", "cost": {},
                                 "sensitivity": c.sensitivity, "schema": SCHEMA})
            sel.observe(o)
    return stats


def _main() -> None:
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="component manifests, composition checks, conformance")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("manifests")
    c = sub.add_parser("check")
    c.add_argument("composition")
    sub.add_parser("conformance")
    a = ap.parse_args()
    if a.cmd == "manifests":
        print(json.dumps({k: m.to_dict() for k, m in MANIFESTS.items()}, indent=2))
    elif a.cmd == "check":
        with open(a.composition, encoding="utf-8") as f:
            print(json.dumps(check_composition(json.load(f)), indent=2))
    else:
        rep = {}
        for g in ("two_hop", "bounded", "pairwise_filtered"):
            rep[f"p3.{g}"] = conformance(lambda g=g: HypothesisGenerator(g))
        for g in ("periodic_hashed", "eligible_random", "gbc"):
            rep[f"p2.{g}"] = conformance(lambda g=g: ItemScheduler(g))
        rep["p1.interest_selector"] = selector_conformance(InterestSelector)
        print(json.dumps(rep, indent=2))
        sys.exit(0 if all(all(v.values()) for v in rep.values()) else 1)


if __name__ == "__main__":
    _main()
