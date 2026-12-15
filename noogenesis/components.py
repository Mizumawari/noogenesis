"""Components: typed payloads, manifests, a registry, built-in adapters and
role-based conformance (schema 2).

Noogenesis does not prescribe a cognitive architecture. A host (an
adopting agent) composes the components it wants; the runtime in
``noogenesis/agent.py`` owns identity, provenance, sensitivity,
idempotency, persistence and budgets, so components stay small:

- **generator**: ``propose(view, budget, tick) -> list[proposal]`` from
  stored evidence, with no new external event required (idle ticks).
- **selector**: ``select(proposals, budget, tick) -> list[proposal]``
  (a subset, by object).
- both: ``observe(proposal, outcome)``, ``state() -> dict`` (JSON),
  ``load(dict)``, ``last_work() -> int``.

A proposal a component returns is a dict ``{target, claim, test, reason,
provenance: [evidence ids], body: {...}}``. Ids, sensitivity, time and
lineage are added by the runtime, never trusted from the component.

A manifest is a declaration: what the component consumes (payload types),
its role, capabilities, config schema with bounds and defaults, state
semantics and work ceiling. It grants nothing, and conformance is not a
security sandbox or independent verification. In-process components run
with the host's privileges; only register code you have read.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import re
from dataclasses import asdict, dataclass

from . import gbc, hypotheses, interest

SCHEMA = 2
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
SENSITIVITY = ("public", "internal", "restricted")
MAX_JSON_BYTES = 16 * 1024
MAX_DEPTH = 8


def most_restrictive(levels) -> str:
    levels = list(levels) or ["public"]
    return max(levels, key=SENSITIVITY.index)


def check_json(value, max_bytes: int = MAX_JSON_BYTES, depth: int = 0) -> None:
    """Finite numbers, string keys, bounded depth and size."""
    if depth > MAX_DEPTH:
        raise ValueError("value nested too deeply")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite number")
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError("object keys must be strings")
            check_json(v, max_bytes, depth + 1)
    elif isinstance(value, list):
        for v in value:
            check_json(v, max_bytes, depth + 1)
    elif not (value is None or isinstance(value, (str, int, float, bool))):
        raise ValueError(f"unsupported JSON value {type(value).__name__}")
    if depth == 0 and len(json.dumps(value, ensure_ascii=False).encode()) > max_bytes:
        raise ValueError("value exceeds the size cap")


def _str(v, name, n=200):
    if not isinstance(v, str) or not 0 < len(v) <= n:
        raise ValueError(f"{name} must be a non-empty string (<= {n})")


def _int(v, name, lo=-10 ** 12, hi=10 ** 12):
    if type(v) is not int or not lo <= v <= hi:
        raise ValueError(f"{name} must be an int in [{lo}, {hi}]")


# ---- typed evidence payloads -------------------------------------------------------

def _relation(b):
    for k in ("a", "b", "ctx"):
        if not isinstance(b.get(k), str) or not ID_RE.match(b[k]):
            raise ValueError(f"relation.{k} must be an identifier")
    if type(b.get("sign")) is not int or b["sign"] not in (1, -1):
        raise ValueError("relation.sign must be 1 or -1")
    s = b.get("strength", 0.5)
    if not isinstance(s, (int, float)) or isinstance(s, bool) or not 0 <= s <= 1:
        raise ValueError("relation.strength must be in [0, 1]")
    if "source" in b:
        _str(b["source"], "relation.source", 64)


def _null(b):
    for k in ("a", "c", "ctx"):
        if not isinstance(b.get(k), str) or not ID_RE.match(b[k]):
            raise ValueError(f"null_result.{k} must be an identifier")


def _item(b):
    if b.get("item_kind") not in gbc.KINDS:
        raise ValueError("item.item_kind must be question, contradiction or failed_hypothesis")
    for k in ("after_tick", "created_at"):
        if k in b:
            _int(b[k], f"item.{k}")
    if "stale_after" in b:
        _int(b["stale_after"], "item.stale_after", 0)
    if "revision" in b:
        _int(b["revision"], "item.revision", 1, 10 ** 6)
    if "needs_new_evidence" in b and type(b["needs_new_evidence"]) is not bool:
        raise ValueError("item.needs_new_evidence must be a bool")


PAYLOADS = {"relation": _relation, "null_result": _null, "item": _item, "note": lambda b: None}
EXT_RE = re.compile(r"^x-[a-z0-9-]{1,32}/[a-z0-9_-]{1,32}@\d+$")


def validate_payload(body: dict) -> None:
    t = body.get("type")
    if t in PAYLOADS:
        PAYLOADS[t](body)
    elif not (isinstance(t, str) and EXT_RE.match(t)):
        raise ValueError("payload type must be built-in or an extension 'x-<ns>/<name>@<version>'")


# ---- manifests and registry ---------------------------------------------------------

@dataclass(frozen=True)
class Manifest:
    name: str
    version: str
    role: str                         # generator | selector
    consumes: tuple[str, ...]         # payload types (generators); () for selectors
    capabilities: tuple[str, ...]
    config: dict                      # key -> {"type", "min", "max", "default"}
    max_work_per_tick: int
    state: str = "durable"
    side_effects: str = "none"
    schema: int = SCHEMA

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["consumes"], d["capabilities"] = list(self.consumes), list(self.capabilities)
        return d


CAPABILITIES = ("deterministic", "learns_from_outcomes", "durable_state", "requeues_unselected")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_value(k, spec, v):
    ok = type(v) is int if spec["type"] == "int" else _num(v)
    if not ok or not spec["min"] <= v <= spec["max"]:
        raise ValueError(f"config {k}={v!r} outside {spec['min']}..{spec['max']} ({spec['type']})")


def validate_manifest(d) -> Manifest:
    need = set(Manifest.__dataclass_fields__)
    if not isinstance(d, dict) or set(d) != need or d.get("schema") != SCHEMA:
        raise ValueError("manifest keys or schema mismatch")
    if not isinstance(d["name"], str) or not NAME_RE.match(d["name"]):
        raise ValueError("manifest name must be a lower-case identifier")
    if not isinstance(d["version"], str) or not re.match(r"^\d+\.\d+\.\d+$", d["version"]):
        raise ValueError("version must be semantic (x.y.z)")
    if d["role"] not in ("generator", "selector"):
        raise ValueError("role must be generator or selector")
    if not isinstance(d["consumes"], list) or any(
            not (c in PAYLOADS or (isinstance(c, str) and EXT_RE.match(c))) for c in d["consumes"]):
        raise ValueError("consumes must list payload types")
    if d["role"] == "generator" and not d["consumes"]:
        raise ValueError("a generator must consume at least one payload type")
    if not isinstance(d["capabilities"], list) or any(c not in CAPABILITIES for c in d["capabilities"]):
        raise ValueError(f"capabilities must be from {CAPABILITIES}")
    if d["side_effects"] != "none":
        raise ValueError("only side-effect-free components are supported")
    if d["state"] not in ("none", "durable"):
        raise ValueError("state must be none or durable")
    _int(d["max_work_per_tick"], "max_work_per_tick", 1, 10 ** 9)
    if not isinstance(d["config"], dict):
        raise ValueError("config must be an object")
    for k, spec in d["config"].items():
        if not (isinstance(spec, dict) and set(spec) == {"type", "min", "max", "default"}
                and spec["type"] in ("int", "float") and _num(spec["min"]) and _num(spec["max"])
                and spec["min"] <= spec["max"]):
            raise ValueError(f"invalid config spec for {k}")
        _check_value(k, spec, spec["default"])
    return Manifest(d["name"], d["version"], d["role"], tuple(d["consumes"]),
                    tuple(d["capabilities"]), copy.deepcopy(d["config"]), d["max_work_per_tick"],
                    d["state"], d["side_effects"], d["schema"])


def resolve_config(m: Manifest, cfg: dict) -> dict:
    if not isinstance(cfg, dict):
        raise ValueError("config must be an object")
    unknown = set(cfg) - set(m.config)
    if unknown:
        raise ValueError(f"{m.name}: unknown config keys {sorted(unknown)}")
    out = {}
    for k, spec in m.config.items():
        v = cfg.get(k, spec["default"])
        _check_value(k, spec, v)
        out[k] = v
    return out


class Registry:
    """Explicit registry: built-ins plus whatever the owner registers.
    Nothing is discovered, downloaded or installed automatically."""

    def __init__(self, builtins: bool = True) -> None:
        self._m: dict[str, Manifest] = {}
        self._f: dict[str, object] = {}
        if builtins:
            for m, f in BUILTINS:
                self.register(m, f)

    def register(self, manifest, factory) -> Manifest:
        m = manifest if isinstance(manifest, Manifest) else validate_manifest(manifest)
        if m.ref in self._m:
            raise ValueError(f"{m.ref} already registered")
        if not callable(factory):
            raise ValueError("factory must be callable")
        self._m[m.ref], self._f[m.ref] = m, factory
        return m

    def register_file(self, path: str) -> Manifest:
        """Register a component file ``{"manifest": {...}, "factory": "file.py:Class"}``.
        The Python file must sit in the same directory. This executes local
        code the owner placed there; nothing is fetched."""
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or set(d) != {"manifest", "factory"} or not isinstance(d["factory"], str):
            raise ValueError("component file needs manifest and factory")
        # Validate manifest and duplicate registration BEFORE executing any local Python file.
        m = validate_manifest(d["manifest"])
        if m.ref in self._m:
            raise ValueError(f"{m.ref} already registered")
        mod_file, _, cls = d["factory"].partition(":")
        base = os.path.dirname(os.path.realpath(path))
        target = os.path.realpath(os.path.join(base, mod_file))
        if os.path.dirname(target) != base or not target.endswith(".py") or not cls.isidentifier():
            raise ValueError("factory must be 'file.py:Class' in the same directory")
        import hashlib
        tag = hashlib.sha256(target.encode()).hexdigest()[:10]
        spec = importlib.util.spec_from_file_location(
            f"noogenesis_local_{os.path.basename(target)[:-3]}_{tag}", target)
        if spec is None or spec.loader is None:
            raise ValueError(f"cannot load module from {target}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return self.register(m, getattr(mod, cls))

    def get(self, ref: str) -> Manifest:
        if ref not in self._m:
            raise ValueError(f"unknown component {ref} (register it explicitly)")
        return self._m[ref]

    def create(self, ref: str, config: dict, identity: str):
        return self._f[ref](resolve_config(self.get(ref), config), identity)

    def refs(self) -> list[str]:
        return sorted(self._m)


# ---- composition ---------------------------------------------------------------------

COMP_KEYS = {"schema", "name", "components", "budgets", "permissions"}
BUDGET_KEYS = {"candidates_per_tick": (0, 1000), "max_pending": (1, 10_000),
               "max_evidence": (1, 1_000_000), "work_per_tick": (1, 10 ** 9),
               "proposal_ttl": (1, 10 ** 6), "max_state_bytes": (1024, 256 * 1024 * 1024)}


def check_composition(d, registry: Registry) -> dict:
    """Validate a composition against an explicit registry; raises ValueError
    if not admissible. Feedback is asynchronous (outcomes), so components form
    a pipeline: enabled generators, then enabled selectors in order."""
    if not isinstance(d, dict) or set(d) != COMP_KEYS or d["schema"] != SCHEMA:
        raise ValueError("composition keys or schema mismatch")
    if not isinstance(d["name"], str) or not NAME_RE.match(d["name"]):
        raise ValueError("composition name must be a lower-case identifier")
    if d["permissions"] != []:
        raise ValueError("this runtime grants no permissions; 'permissions' must be []")
    b = d["budgets"]
    if not isinstance(b, dict) or set(b) != set(BUDGET_KEYS):
        raise ValueError(f"budgets need exactly {sorted(BUDGET_KEYS)}")
    for k, (lo, hi) in BUDGET_KEYS.items():
        _int(b[k], f"budgets.{k}", lo, hi)
    comps = d["components"]
    if not isinstance(comps, list) or not comps:
        raise ValueError("components must be a non-empty list")
    ids, gens, work = set(), 0, 0
    for c in comps:
        if not isinstance(c, dict) or set(c) != {"id", "component", "config", "enabled"}:
            raise ValueError(f"component entry needs id, component, config, enabled: {c!r}")
        if not isinstance(c["id"], str) or not NAME_RE.match(c["id"]) or c["id"] in ("host", "runtime"):
            raise ValueError(f"invalid or reserved component id {c['id']!r}")
        if c["id"] in ids:
            raise ValueError(f"duplicate component id {c['id']}")
        ids.add(c["id"])
        if type(c["enabled"]) is not bool:
            raise ValueError("enabled must be a bool")
        m = registry.get(c["component"])
        resolve_config(m, c["config"])
        if c["enabled"]:
            gens += m.role == "generator"
            work += m.max_work_per_tick
    if gens == 0:
        raise ValueError("at least one enabled generator is required")
    if work > b["work_per_tick"]:
        raise ValueError(f"declared work ceilings ({work}) exceed budgets.work_per_tick")
    return {"components": len(comps), "enabled_generators": gens, "declared_work": work,
            "admissible": True}


# ---- built-in adapters ------------------------------------------------------------------

class _Base:
    def __init__(self, config: dict, identity: str) -> None:
        self.config, self.identity, self._work = config, identity, 0

    def last_work(self) -> int:
        return self._work

    def observe(self, proposal: dict, outcome: dict) -> None:
        pass

    def state(self) -> dict:
        return {}

    def load(self, state: dict) -> None:
        pass


class P3Generator(_Base):
    """P3 templates over ``relation`` and ``null_result`` evidence."""

    TEMPLATES = ("chain",)
    MAX_PROPOSED = 10_000

    def __init__(self, config, identity):
        super().__init__(config, identity)
        self.proposed: list[list] = []
        self.cursor, self.snap = 0, ""

    def propose(self, view, budget, tick):
        obs, nulls = [], []
        for e in view:
            b = e["body"]
            if b["type"] == "relation":
                obs.append(hypotheses.Observation(e["id"], b["a"], b["b"], b["sign"], b["ctx"],
                                                  b.get("source", "unknown"), float(b.get("strength", 0.5))))
            elif b["type"] == "null_result":
                nulls.append(hypotheses.NullResult(e["id"], b["a"], b["c"], b["ctx"]))
        snap = hypotheses.MemorySnapshot(tuple(obs), tuple(nulls))
        h = snap.hash()
        if h != self.snap:                      # new evidence: search again, keep what was proposed
            self.snap, self.cursor = h, 0
        seen = {tuple(k) for k in self.proposed}
        out, used, i = [], 0, 0
        cap = self.config["compute"]
        for x in hypotheses.template_stream(snap, self.TEMPLATES):
            i += 1
            if i <= self.cursor:
                continue
            if used >= cap or len(out) >= budget:
                break
            used += 1
            self.cursor = i
            if x is None or snap.known(x.key) or x.key in seen:
                continue
            seen.add(x.key)
            out.append({"target": f"{x.key[1]}->{x.key[2]}@{x.key[-1]}", "claim": x.claim,
                        "test": x.test_protocol, "reason": x.template,
                        "provenance": list(x.provenance),
                        "body": {"key": list(x.key), "alternative": x.alternative,
                                 "assumptions": list(x.assumptions), "topic": x.key[1],
                                 "rank_score": x.rank_score}})
            self.proposed.append(list(x.key))
        del self.proposed[:-self.MAX_PROPOSED]
        self._work = used + len(view)
        return out

    def observe(self, proposal, outcome):
        if outcome["disposition"] == "not_selected":          # requeue for a later tick
            key = proposal["body"]["key"]
            if key in self.proposed:
                self.proposed.remove(key)
            self.cursor = 0

    def state(self):
        return {"proposed": self.proposed, "cursor": self.cursor, "snap": self.snap}

    def load(self, s):
        if not isinstance(s, dict) or set(s) != {"proposed", "cursor", "snap"}:
            raise ValueError("p3 state mismatch")
        self.proposed = [list(k) for k in s["proposed"]][-self.MAX_PROPOSED:]
        self.cursor, self.snap = int(s["cursor"]), str(s["snap"])


class P3Bounded(P3Generator):
    TEMPLATES = hypotheses.TEMPLATES


class P2Scheduler(_Base):
    """P2 scheduling of stored ``item`` evidence (which item to re-examine)."""

    GEN = "periodic_hashed"

    def __init__(self, config, identity):
        super().__init__(config, identity)
        self.cfg = gbc.GenConfig(k=1, cooldown=config["cooldown"], ttl=config["ttl"],
                                 max_pending=config["max_pending"],
                                 max_attempts_per_item=config["max_attempts"])
        rid = re.sub(r"[^A-Za-z0-9_.-]", "-", identity)[:64]
        self.mem, self.ledger = gbc.Memory(), gbc.Ledger(run_id=rid)

    def propose(self, view, budget, tick):
        for e in view:
            b = e["body"]
            if b["type"] != "item":
                continue
            if b["item_kind"] == "contradiction" and len(e["provenance"]) != 2:
                continue                                  # a contradiction needs two refs
            self.mem.add(gbc.MemoryItem(e["id"], b["item_kind"], b.get("subject", "general")[:128],
                                        b.get("claim", e["id"])[:2000], b.get("created_at", -1),
                                        tuple(e["provenance"])[:16], b.get("after_tick", 0),
                                        b.get("needs_new_evidence", False), b.get("stale_after", 0),
                                        b.get("revision", 1)))
        if budget == 0:
            self._work = len(view)
            return []
        cfg = gbc.GenConfig(**{**asdict(self.cfg), "k": budget})
        cost = gbc.TickCost()
        cs = gbc.step(self.GEN, self.mem, self.ledger, cfg, tick, 0, None, cost)
        self._work = cost.work + len(view)
        return [{"target": c.item_id, "claim": c.spec, "test": f"re-examine this {c.kind}",
                 "reason": c.reason, "provenance": [c.item_id],
                 "body": {"attempt_id": c.attempt_id, "topic": c.topic, "kind": c.kind}} for c in cs]

    def observe(self, proposal, outcome):
        if outcome["disposition"] != "verified" or outcome["useful"] is None:
            return                                        # inconclusive / unselected: attempt expires
        self.ledger.record_result(gbc.VerifiedResult(
            proposal["body"]["attempt_id"], outcome["useful"], outcome["evidence_ref"], "adjudicator",
            outcome["at"], resolves_item=outcome["resolves_item"]), outcome["at"], self.mem)

    def state(self):
        return {"memory": self.mem.to_dict(), "ledger": self.ledger.to_dict()}

    def load(self, s):
        self.mem = gbc.Memory.from_dict(copy.deepcopy(s["memory"]))
        self.ledger = gbc.Ledger.from_dict(copy.deepcopy(s["ledger"]), self.mem)


class P2Eligible(P2Scheduler):
    GEN = "eligible_random"


class P1Selector(_Base):
    """Orders proposals by topic interest learned from verified outcomes on
    proposals it was shown (keyed by proposal id, so a re-sent outcome cannot
    count twice)."""

    MAX_TOPICS = 4096

    def __init__(self, config, identity):
        super().__init__(config, identity)
        self.icfg = interest.Config(half_life=float(config["half_life"]), trusted_reporters=("runtime",),
                                    reorder_window=1e6, replay_horizon=1e6, max_topics=self.MAX_TOPICS)
        self.st = interest.InterestState("selector", self.icfg)

    def select(self, proposals, budget, tick):
        self._work = len(proposals)
        return sorted(proposals, key=lambda p: (-self.st.weight(str(p["body"].get("topic", p["target"]))[:128],
                                                                tick), p["id"]))[:budget]

    def observe(self, proposal, outcome):
        if outcome["disposition"] != "verified" or outcome["truth"] not in ("confirmed", "refuted"):
            return
        topic = str(proposal["body"].get("topic", proposal["target"]))[:128]
        self.st.apply(interest.Outcome(("proposal", proposal["id"]), topic, float(outcome["at"]),
                                       "processed", outcome["truth"], "runtime", outcome["evidence_ref"]))

    def state(self):
        return {"interest": self.st.to_dict()}

    def load(self, s):
        self.st = interest.InterestState.from_dict(copy.deepcopy(s["interest"]), "selector", self.icfg)


def _man(name, role, consumes, caps, config, work):
    return Manifest(name, "1.0.0", role, consumes, caps, config, work)


def _i(lo, hi, d):
    return {"type": "int", "min": lo, "max": hi, "default": d}


_P2CFG = {"cooldown": _i(0, 10_000, 10), "ttl": _i(1, 10_000, 20), "max_pending": _i(1, 10_000, 50),
          "max_attempts": _i(1, 100, 3)}
BUILTINS = [
    (_man("p3-two-hop", "generator", ("relation", "null_result"),
          ("deterministic", "durable_state", "requeues_unselected"), {"compute": _i(1, 100_000, 200)},
          200_000), P3Generator),
    (_man("p3-bounded", "generator", ("relation", "null_result"),
          ("deterministic", "durable_state", "requeues_unselected"), {"compute": _i(1, 100_000, 200)},
          200_000), P3Bounded),
    (_man("p2-periodic", "generator", ("item",), ("deterministic", "durable_state", "learns_from_outcomes"),
          dict(_P2CFG), 1_000_000), P2Scheduler),
    (_man("p2-eligible", "generator", ("item",), ("deterministic", "durable_state", "learns_from_outcomes"),
          dict(_P2CFG), 1_000_000), P2Eligible),
    (_man("p1-interest", "selector", (), ("deterministic", "durable_state", "learns_from_outcomes"),
          {"half_life": {"type": "float", "min": 1.0, "max": 1e6, "default": 40.0}}, 100_000), P1Selector),
]


# ---- role-based conformance -------------------------------------------------------------

def _ev(i, body, sens="internal", prov=()):
    return {"id": f"ev{i}", "kind": "evidence", "at": 0, "sensitivity": sens,
            "provenance": list(prov), "body": body}


def default_fixture(m: Manifest) -> list[dict]:
    """Small evidence set covering the payload types a manifest consumes;
    callers should pass their own fixture for custom payloads."""
    out = []
    if "relation" in m.consumes:
        for i, (a, b, s) in enumerate([("a", "b", 1), ("b", "c", -1), ("c", "d", 1), ("b", "e", 1)]):
            out.append(_ev(i, {"type": "relation", "a": a, "b": b, "sign": s, "ctx": "ctxa",
                               "strength": 0.8, "subject": a, "claim": f"{a} affects {b}"}))
    if "item" in m.consumes:
        for i, (k, extra, prov) in enumerate([("contradiction", {}, ("r1", "r2")),
                                              ("failed_hypothesis", {"after_tick": 1}, ("r3",)),
                                              ("question", {"stale_after": 2}, ("r4",))]):
            out.append(_ev(10 + i, {"type": "item", "item_kind": k, "subject": "t", "claim": f"{k} {i}",
                                    "created_at": -1, **extra}, prov=prov))
    if "note" in m.consumes:
        out.append(_ev(20, {"type": "note", "subject": "n", "claim": "check the data gap"}))
    return out


def _verified(t, ok):
    return {"disposition": "verified", "useful": ok, "truth": "confirmed" if ok else "refuted",
            "resolves_item": False, "evidence_ref": f"e{t}", "at": t + 1}


def conformance(registry: Registry, ref: str, config: dict | None = None,
                fixture: list[dict] | None = None, ticks: int = 6, budget: int = 2) -> dict:
    """Mandatory protocol checks for any registered component by role, plus
    optional checks for declared capabilities. Never raises because of the
    component; failures are listed."""
    m = registry.get(ref)
    cfg = config or {}
    failures: list[str] = []
    mand: dict[str, bool] = {}
    opt: dict[str, bool] = {}

    def guard(name, fn, bucket=None):
        bucket = mand if bucket is None else bucket
        try:
            ok = bool(fn())
            if not ok:
                failures.append(f"{name}: check returned false")
        except Exception as e:                    # noqa: BLE001 - report, do not crash
            ok = False
            failures.append(f"{name}: {type(e).__name__}: {e}")
        bucket[name] = ok

    def make():
        return registry.create(ref, cfg, f"conformance.{m.name}")

    if m.role == "generator":
        ev = fixture if fixture is not None else default_fixture(m)
        ids = {e["id"] for e in ev} | {p for e in ev for p in e["provenance"]}
        frozen = json.dumps(ev, sort_keys=True)

        def run(c, t0, t1):
            res = []
            for t in range(t0, t1):
                ps = c.propose(copy.deepcopy(ev), budget, t)
                res.append(ps)
                for i, p in enumerate(ps):
                    c.observe({**p, "id": f"p{t}-{i}"}, _verified(t, False))
            return res

        def shape():
            for tick in run(make(), 0, ticks):
                if not isinstance(tick, list):
                    return False
                for p in tick:
                    if not (isinstance(p, dict) and {"target", "claim", "test", "reason", "provenance",
                                                     "body"} <= set(p)):
                        return False
                    _str(p["target"], "target", 500)
                    _str(p["claim"], "claim", 2000)
                    _str(p["test"], "test", 2000)
                    if not CODE_RE.match(p["reason"]) or not isinstance(p["body"], dict):
                        return False
                    check_json(p["body"])
            return True

        def round_trip():
            ref_run = run(make(), 0, ticks)
            c = make()
            first = run(c, 0, ticks // 2)
            s = json.loads(json.dumps(c.state()))
            check_json(s, max_bytes=64 * 1024 * 1024)
            c2 = make()
            c2.load(s)
            return first + run(c2, ticks // 2, ticks) == ref_run

        guard("output_shape", shape)
        guard("budget_respected", lambda: all(len(t) <= budget for t in run(make(), 0, ticks)))
        guard("zero_budget_yields_nothing", lambda: make().propose(copy.deepcopy(ev), 0, 0) == [])
        guard("empty_input_ok", lambda: make().propose([], budget, 0) == [])
        guard("inputs_not_mutated", lambda: (run(make(), 0, 2), json.dumps(ev, sort_keys=True) == frozen)[1])
        guard("provenance_resolves", lambda: all(p["provenance"] and set(p["provenance"]) <= ids
                                                 for t in run(make(), 0, ticks) for p in t))
        guard("work_reported", lambda: (lambda c: (c.propose(copy.deepcopy(ev), budget, 0),
                                                   type(c.last_work()) is int and c.last_work() >= 0)[1])(make()))
        guard("state_round_trip", round_trip)
        if "deterministic" in m.capabilities:
            guard("deterministic", lambda: run(make(), 0, ticks) == run(make(), 0, ticks), opt)
    else:
        props = [{"id": f"p{i}", "target": t, "claim": "c", "test": "t", "reason": "x",
                  "provenance": ["e"], "body": {"topic": t}} for i, t in enumerate(["t1", "t2", "t1", "t3"])]
        frozen = json.dumps(props, sort_keys=True)

        def round_trip():
            a = make()
            a.observe(props[1], _verified(1, True))
            b = make()
            b.load(json.loads(json.dumps(a.state())))
            return [p["id"] for p in a.select(copy.deepcopy(props), 4, 3)] == \
                [p["id"] for p in b.select(copy.deepcopy(props), 4, 3)]

        def learns():
            s = make()
            s.observe(props[1], _verified(1, True))
            return s.select(copy.deepcopy(props), 1, 3)[0]["body"]["topic"] == "t2"

        guard("budget_respected", lambda: len(make().select(copy.deepcopy(props), 2, 1)) <= 2)
        guard("zero_budget_yields_nothing", lambda: make().select(copy.deepcopy(props), 0, 1) == [])
        guard("empty_input_ok", lambda: make().select([], 2, 1) == [])
        guard("subset_of_input", lambda: (lambda ps: all(any(p is q for q in ps)
                                                         for p in make().select(ps, 2, 1)))(copy.deepcopy(props)))
        guard("inputs_not_mutated", lambda: (make().select(props, 2, 1),
                                             json.dumps(props, sort_keys=True) == frozen)[1])
        guard("state_round_trip", round_trip)
        if "learns_from_outcomes" in m.capabilities:
            guard("learns_from_outcomes", learns, opt)
    return {"component": ref, "role": m.role, "mandatory": mand, "optional": opt, "failures": failures,
            "passed": all(mand.values()) and all(opt.values())}


def _main() -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="component manifests, composition check, conformance")
    ap.add_argument("cmd", choices=["manifests", "check", "conformance"])
    ap.add_argument("path", nargs="?", help="composition file (check)")
    ap.add_argument("--component-file", action="append", default=[],
                    help="register a local component file first (executes its code)")
    a = ap.parse_args()
    reg = Registry()
    for f in a.component_file:
        reg.register_file(f)
    if a.cmd == "manifests":
        print(json.dumps({r: reg.get(r).to_dict() for r in reg.refs()}, indent=2))
        return 0
    if a.cmd == "check":
        with open(a.path, encoding="utf-8") as f:
            try:
                print(json.dumps(check_composition(json.load(f), reg), indent=2))
            except ValueError as e:
                print(json.dumps({"admissible": False, "error": str(e)}))
                return 1
        return 0
    reps = [conformance(reg, r) for r in reg.refs()]
    print(json.dumps(reps, indent=2))
    return 0 if all(r["passed"] for r in reps) else 1


if __name__ == "__main__":
    raise SystemExit(_main())
