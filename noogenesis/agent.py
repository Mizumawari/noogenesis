"""Host-facing runtime for one persistent logical agent (alpha).

One workspace directory holds one logical individual: its identity, its
composition of components, its evidence, its pending proposals and its
learned state. Processes come and go (restart, VM suspension, one-shot
invocations); the logical agent persists in the workspace.

Commands (``python -m noogenesis.agent <cmd> --root DIR --agent ID``),
each one atomic transaction under a single-writer lock:

- ``init --composition FILE`` creates the workspace (never overwrites).
- ``check`` validates identity, state, registry and composition.
- ``ingest FILE.jsonl`` adds authorised evidence (typed, deduplicated,
  bounded; sensitivity kept).
- ``tick [--n N]`` runs bounded idle ticks: generators propose from stored
  evidence (no new external event needed), selectors choose, the rest is
  handed back; per-tick accounting is recorded even with zero output.
- ``proposals [--claim BY]`` lists (and optionally claims) pending
  proposals. Nothing is ever executed by the runtime.
- ``submit FILE.jsonl`` takes outcome lines ``{"outcome": {...}, "mac": hex}``
  authenticated with the workspace key (HMAC-SHA256). The trust boundary is
  the local process that can read ``secret.key`` (mode 0600); there is no
  network authentication.
- ``status``; ``component add|replace|disable|enable|retire``;
  ``register-component FILE``; ``snapshots``; ``rollback --to GEN``;
  ``export-composition``.

State is committed with a checksum and generation via temp file, fsync,
rename and directory fsync. A missing or corrupt state, or one that belongs
to another agent or instance, fails closed. In-process components run with
the host's privileges: this is not a sandbox.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import tempfile

from . import components as C

RUNTIME_VERSION = "0.2.0a1"
STATE_SCHEMA = 1
AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
DISPOSITIONS = ("verified", "rejected", "inconclusive")
TRUTH = ("confirmed", "refuted", "unknown")
HISTORY_KEEP = 50
OVERSAMPLE = 3          # generators may offer up to 3x the room when a selector is enabled
SNAPSHOT_KEEP = 20


class AgentError(Exception):
    """A refused operation; the state is unchanged."""


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(obj) -> str:
    return hashlib.sha256(_canon(obj)).hexdigest()


def sign_outcome(key_hex: str, outcome: dict) -> str:
    return hmac.new(bytes.fromhex(key_hex), _canon(outcome), hashlib.sha256).hexdigest()


def _fsync_dir(d: str) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_atomic(path: str, data: bytes, mode: int = 0o600, crash: str = "") -> None:
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.tmp.", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if crash == "before":
            os.kill(os.getpid(), 9)
        os.replace(tmp, path)
        _fsync_dir(d)
        if crash == "after":
            os.kill(os.getpid(), 9)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class Workspace:
    def __init__(self, root: str, agent_id: str) -> None:
        if not isinstance(agent_id, str) or not AGENT_RE.match(agent_id):
            raise AgentError("agent id must match [a-z0-9][a-z0-9-]{0,23}")
        self.agent_id = agent_id
        self.dir = os.path.join(os.path.abspath(root), agent_id)
        self.state_path = os.path.join(self.dir, "state.json")
        self._lock = None

    def p(self, *parts) -> str:
        return os.path.join(self.dir, *parts)

    # -- locking --

    def __enter__(self) -> "Workspace":
        if not os.path.isdir(self.dir):
            raise AgentError(f"no workspace at {self.dir}; run init explicitly")
        fd = os.open(self.p("state.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise AgentError("another writer holds this agent's lock") from None
        self._lock = fd
        for name in os.listdir(self.dir):
            if name.startswith(".state.json.tmp."):
                os.unlink(self.p(name))
        return self

    def __exit__(self, *exc) -> None:
        if self._lock is not None:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
            os.close(self._lock)
            self._lock = None

    # -- identity, key, registry --

    def identity(self) -> dict:
        with open(self.p("identity.json"), encoding="utf-8") as f:
            ident = json.load(f)
        if ident.get("agent_id") != self.agent_id or not re.match(r"^[0-9a-f]{12}$", ident.get("instance_id", "")):
            raise AgentError("identity.json does not match this agent")
        return ident

    def key(self) -> str:
        path = self.p("secret.key")
        if os.stat(path).st_mode & 0o077:
            raise AgentError("secret.key must not be readable by group or others")
        with open(path, encoding="ascii") as f:
            k = f.read().strip()
        if not re.match(r"^[0-9a-f]{64}$", k):
            raise AgentError("malformed secret.key")
        return k

    def registry(self, files: list[dict]) -> C.Registry:
        reg = C.Registry()
        for entry in files:
            path = self.p("components", entry["json"])
            for name, want in (("json", entry["json_sha256"]), ("py", entry["py_sha256"])):
                fpath = self.p("components", entry[name])
                with open(fpath, "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() != want:
                        raise AgentError(f"registered component file changed: {entry[name]}")
            reg.register_file(path)
        return reg

    # -- state --

    def load(self) -> dict:
        if not os.path.exists(self.state_path):
            raise AgentError("state.json missing; refusing to start from nothing (fail closed)")
        if os.path.getsize(self.state_path) > 512 * 1024 * 1024:
            raise AgentError("state too large")
        with open(self.state_path, encoding="utf-8") as f:
            st = json.load(f)
        body = {k: v for k, v in st.items() if k != "checksum"}
        if st.get("checksum") != _sha(body):
            raise AgentError("state checksum mismatch (corrupt or edited)")
        ident = self.identity()
        if (st.get("agent_id"), st.get("instance_id"), st.get("schema")) != \
                (ident["agent_id"], ident["instance_id"], STATE_SCHEMA):
            raise AgentError("state belongs to another agent, instance or schema")
        return st

    def commit(self, st: dict, crash: str = "") -> None:
        st = copy.deepcopy(st)
        st["generation"] = st.get("generation", -1) + 1
        st.pop("checksum", None)
        st["checksum"] = _sha(st)
        data = _canon(st)
        limit = st["composition"]["budgets"]["max_state_bytes"]
        if len(data) > limit:
            raise AgentError(f"state would exceed max_state_bytes ({len(data)} > {limit}); not committed")
        _write_atomic(self.state_path, data, crash=crash)


def _crash(cmd: str) -> str:
    v = os.environ.get("NOOGENESIS_CRASH", "")          # testing only: "<cmd>:before|after"
    c, _, when = v.partition(":")
    return when if c == cmd and when in ("before", "after") else ""


# ---- lifecycle -------------------------------------------------------------------------

def init(root: str, agent_id: str, composition: dict, component_files: list[str] = (),
         instance_id: str | None = None) -> dict:
    """Create a workspace. ``instance_id`` is normally random; pass one only to
    reproduce a run or migrate an existing individual."""
    ws = Workspace(root, agent_id)
    if os.path.exists(ws.dir):
        raise AgentError(f"{ws.dir} already exists; init never overwrites")
    os.makedirs(ws.p("components"), mode=0o700)
    os.makedirs(ws.p("snapshots"), mode=0o700)
    try:
        files = [_copy_component(ws, f) for f in component_files]
        reg = ws.registry(files)
        C.check_composition(composition, reg)
        if instance_id is not None and not re.match(r"^[0-9a-f]{12}$", instance_id):
            raise AgentError("instance id must be 12 lower-case hex characters")
        ident = {"schema": 1, "agent_id": agent_id, "instance_id": instance_id or secrets.token_hex(6),
                 "runtime_version": RUNTIME_VERSION}
        _write_atomic(ws.p("identity.json"), _canon(ident), 0o600)
        _write_atomic(ws.p("secret.key"), (secrets.token_hex(32) + "\n").encode(), 0o600)
        st = {"schema": STATE_SCHEMA, "agent_id": agent_id, "instance_id": ident["instance_id"],
              "runtime_version": RUNTIME_VERSION, "tick": 0, "composition": composition,
              "registry_files": files, "evidence": {}, "ingest": {"count": 0, "chain": _sha("")},
              "components": {}, "proposals": {}, "outcomes": {},
              "status": {"last_ok_tick": None, "last_error": None, "ticks": 0, "last_outcome": None,
                         "suppressed": {}, "history": []}}
        rt = Runtime(ws, st, reg)
        for c in composition["components"]:
            rt.fresh_component(c)
        with ws:
            ws.commit(rt.st)
        return {"agent_id": agent_id, "instance_id": ident["instance_id"], "workspace": ws.dir}
    except Exception:
        shutil.rmtree(ws.dir, ignore_errors=True)
        raise


def _file_sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _copy_component(ws: Workspace, json_path: str) -> dict:
    with open(json_path, encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict) or not isinstance(d.get("manifest"), dict):
        raise AgentError("component file needs a manifest object")
    m = C.validate_manifest(d["manifest"])
    py = d.get("factory", "").partition(":")[0]
    base_dir = os.path.dirname(os.path.abspath(json_path))
    src_py = os.path.abspath(os.path.join(base_dir, py))
    if os.path.dirname(src_py) != base_dir or not py.endswith(".py") or not os.path.isfile(src_py):
        raise AgentError("factory file must be an existing .py next to the component json")
    jname, pname = os.path.basename(json_path), os.path.basename(src_py)
    src_j_sha, src_p_sha = _file_sha(json_path), _file_sha(src_py)
    rel_dir = ""
    for name, want in ((jname, src_j_sha), (pname, src_p_sha)):
        existing = ws.p("components", name)
        if os.path.exists(existing) and _file_sha(existing) != want:
            rel_dir = f"{m.name}-{m.version}"
            break
    dest_dir = ws.p("components", rel_dir) if rel_dir else ws.p("components")
    for name, want in ((jname, src_j_sha), (pname, src_p_sha)):
        existing = os.path.join(dest_dir, name)
        if os.path.exists(existing) and _file_sha(existing) != want:
            raise AgentError(f"component file already exists with different content: {name}")
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    dst_j, dst_p = os.path.join(dest_dir, jname), os.path.join(dest_dir, pname)
    if not os.path.exists(dst_j):
        shutil.copyfile(json_path, dst_j)
    if not os.path.exists(dst_p):
        shutil.copyfile(src_py, dst_p)
    rel_j = f"{rel_dir}/{jname}" if rel_dir else jname
    rel_p = f"{rel_dir}/{pname}" if rel_dir else pname
    return {"json": rel_j, "py": rel_p, "json_sha256": _file_sha(dst_j), "py_sha256": _file_sha(dst_p)}


class Runtime:
    """In-memory view of one committed state plus live component objects."""

    def __init__(self, ws: Workspace, st: dict, reg: C.Registry) -> None:
        self.ws, self.st, self.reg = ws, st, reg
        self.objs: dict[str, object] = {}
        self.manifests: dict[str, C.Manifest] = {}
        for c in st["composition"]["components"]:
            m = reg.get(c["component"])
            self.manifests[c["id"]] = m
            obj = reg.create(c["component"], c["config"], self._identity(c["id"]))
            cs = st["components"].get(c["id"])
            if cs is not None:
                if cs["ref"] != c["component"] or cs["config_hash"] != _sha(C.resolve_config(m, c["config"])):
                    raise AgentError(f"stored state of {c['id']} was made by another component or config")
                obj.load(copy.deepcopy(cs["state"]))
            self.objs[c["id"]] = obj

    def _identity(self, cid: str) -> str:
        return f"{self.st['agent_id']}.{self.st['instance_id']}.{cid}"

    def fresh_component(self, c: dict) -> None:
        m = self.reg.get(c["component"])
        obj = self.reg.create(c["component"], c["config"], self._identity(c["id"]))
        self.objs[c["id"]], self.manifests[c["id"]] = obj, m
        self.st["components"][c["id"]] = {"ref": m.ref, "config_hash": _sha(C.resolve_config(m, c["config"])),
                                          "state": obj.state(), "status": {"last_ok_tick": None,
                                                                           "last_error": None,
                                                                           "last_work": 0, "overruns": 0}}

    def save_components(self) -> None:
        for cid, obj in self.objs.items():
            s = obj.state()
            C.check_json(s, max_bytes=self.st["composition"]["budgets"]["max_state_bytes"])
            self.st["components"][cid]["state"] = s

    def budgets(self) -> dict:
        return self.st["composition"]["budgets"]

    def enabled(self, role: str) -> list[tuple[str, object, C.Manifest]]:
        return [(c["id"], self.objs[c["id"]], self.manifests[c["id"]])
                for c in self.st["composition"]["components"]
                if c["enabled"] and self.manifests[c["id"]].role == role]

    def _suppress(self, k: str, n: int = 1) -> None:
        s = self.st["status"]["suppressed"]
        s[k] = s.get(k, 0) + n

    # -- ingest --

    def ingest(self, records: list) -> dict:
        rep = {"accepted": 0, "duplicate": 0, "rejected": []}
        ev = self.st["evidence"]
        for r in records:
            try:
                rec = _validate_evidence(r)
            except ValueError as e:
                rep["rejected"].append({"id": r.get("id") if isinstance(r, dict) else None, "reason": str(e)})
                continue
            sha = _sha(rec)
            if rec["id"] in ev:
                if ev[rec["id"]]["sha"] == sha:
                    rep["duplicate"] += 1
                else:
                    rep["rejected"].append({"id": rec["id"], "reason": "conflict: same id, different content"})
                continue
            if len(ev) >= self.budgets()["max_evidence"]:
                rep["rejected"].append({"id": rec["id"], "reason": "queue_full: max_evidence reached"})
                self._suppress("evidence_queue_full")
                continue
            ev[rec["id"]] = {"record": rec, "sha": sha, "seq": self.st["ingest"]["count"]}
            self.st["ingest"]["count"] += 1
            self.st["ingest"]["chain"] = _sha([self.st["ingest"]["chain"], sha])
            rep["accepted"] += 1
        return rep

    # -- tick --

    def _expire(self, t: int) -> int:
        n = 0
        for pid, p in sorted(self.st["proposals"].items()):
            if p["status"] in ("pending", "claimed") and t > p["expires_tick"]:
                p["status"] = "expired"
                n += 1
                self._route(p, {"disposition": "expired", "useful": None, "truth": "unknown",
                                "resolves_item": False, "evidence_ref": "", "at": t})
        return n

    def _route(self, p: dict, outcome: dict) -> None:
        prop = {k: p[k] for k in ("id", "target", "claim", "test", "reason", "provenance", "body")}
        targets = [(p["component"], self.objs.get(p["component"]))] + \
                  [(cid, o) for cid, o, _ in self.enabled("selector")]
        for cid, obj in targets:
            if obj is None or not self._is_enabled(cid):
                continue
            try:
                obj.observe(copy.deepcopy(prop), dict(outcome))
            except Exception as e:                  # noqa: BLE001 - recorded, not fatal
                self.st["components"][cid]["status"]["last_error"] = f"observe: {type(e).__name__}: {e}"

    def _is_enabled(self, cid: str) -> bool:
        return any(c["id"] == cid and c["enabled"] for c in self.st["composition"]["components"])

    def tick(self) -> dict:
        t = self.st["tick"] + 1
        b = self.budgets()
        acct = {"tick": t, "proposed": 0, "selected": 0, "returned": 0, "rejected": 0, "work": 0,
                "errors": [], "backpressure": False, "expired": self._expire(t)}
        evid = self.st["evidence"]
        open_n = sum(p["status"] in ("pending", "claimed") for p in self.st["proposals"].values())
        room = min(b["candidates_per_tick"], b["max_pending"] - open_n)
        cands: list[tuple[str, dict, str]] = []
        offer = max(room, 0) * (OVERSAMPLE if self.enabled("selector") else 1)
        for cid, obj, m in self.enabled("generator"):
            view = [copy.deepcopy(e["record"]) for _, e in sorted(evid.items(), key=lambda x: x[1]["seq"])
                    if e["record"]["body"]["type"] in m.consumes]
            cst = self.st["components"][cid]["status"]
            try:
                out = obj.propose(view, offer, t)
                work = obj.last_work()
            except Exception as e:                      # noqa: BLE001
                cst["last_error"] = f"tick {t}: {type(e).__name__}: {e}"
                acct["errors"].append(cid)
                continue
            # Only a plain int is JSON-safe state; anything else is malformed
            # and must not be stored (it would fail the state commit).
            cst["last_work"] = work if type(work) is int else 0
            if not isinstance(out, list) or type(work) is not int or work < 0 \
                    or work > m.max_work_per_tick or len(out) > offer:
                cst["overruns"] += 1
                cst["last_error"] = f"tick {t}: overrun or malformed output; discarded"
                acct["errors"].append(cid)
                continue
            acct["work"] += work
            for n, prop in enumerate(out):
                try:
                    sens = self._check_proposal(prop)
                except ValueError as e:
                    acct["rejected"] += 1
                    cst["last_error"] = f"tick {t}: proposal rejected: {e}"
                    continue
                pid = f"{self.st['agent_id']}.{self.st['instance_id']}.t{t}.{cid}.{n}"
                cands.append((cid, {**copy.deepcopy(prop), "id": pid}, sens))
            cst["last_ok_tick"] = t
        acct["proposed"] = len(cands)
        if acct["work"] > b["work_per_tick"]:
            acct["errors"].append("runtime:work_per_tick_exceeded")
            self._suppress("work_budget")
            cands = []
        if room <= 0:
            acct["backpressure"] = True
            self._suppress("backpressure")
        chosen = [p for _, p, _ in cands]
        for cid, obj, m in self.enabled("selector"):
            cst = self.st["components"][cid]["status"]
            try:
                pool = [copy.deepcopy(p) for p in chosen]
                sel = obj.select(pool, max(room, 0), t)
                work = obj.last_work()
            except Exception as e:                     # noqa: BLE001
                cst["last_error"] = f"tick {t}: {type(e).__name__}: {e}"
                acct["errors"].append(cid)
                continue
            # Only a plain int is JSON-safe state; anything else is malformed
            # and must not be stored (it would fail the state commit).
            cst["last_work"] = work if type(work) is int else 0
            if type(work) is int and work > 0:
                acct["work"] += work   # charge even discarded overruns
            if (not isinstance(sel, list) or type(work) is not int or work < 0
                    or work > m.max_work_per_tick):
                cst["overruns"] += 1
                cst["last_error"] = f"tick {t}: overrun or malformed output; discarded"
                acct["errors"].append(cid)
                continue
            ids = [p["id"] for p in sel
                   if isinstance(p, dict) and isinstance(p.get("id"), str)]
            if (len(ids) != len(sel) or len(set(ids)) != len(ids)
                    or not set(ids) <= {p["id"] for p in chosen}):
                cst["last_error"] = f"tick {t}: ValueError: selector must return a subset of its input"
                acct["errors"].append(cid)
                continue
            chosen = [p for p in chosen if p["id"] in set(ids)]
            chosen.sort(key=lambda p: ids.index(p["id"]))
            cst["last_ok_tick"] = t
        if acct["work"] > b["work_per_tick"] and chosen:
            acct["errors"].append("runtime:work_per_tick_exceeded")
            self._suppress("work_budget")
            chosen = []
        chosen = chosen[:max(room, 0)]
        keep = {p["id"] for p in chosen}
        for cid, p, sens in cands:
            if p["id"] in keep:
                self.st["proposals"][p["id"]] = {**p, "component": cid, "sensitivity": sens,
                                                 "status": "pending", "created_tick": t,
                                                 "expires_tick": t + b["proposal_ttl"], "claimed_by": None,
                                                 "outcome": None}
            else:
                acct["returned"] += 1
                self._route({**p, "component": cid}, {"disposition": "not_selected", "useful": None,
                                                      "truth": "unknown", "resolves_item": False,
                                                      "evidence_ref": "", "at": t})
        acct["selected"] = len(keep)
        self.st["tick"] = t
        st = self.st["status"]
        st["ticks"] += 1
        st["history"] = (st["history"] + [acct])[-HISTORY_KEEP:]
        if acct["errors"]:
            st["last_error"] = f"tick {t}: {acct['errors']}"
        else:
            st["last_ok_tick"] = t
        return acct

    def _check_proposal(self, p) -> str:
        if not isinstance(p, dict) or set(p) != {"target", "claim", "test", "reason", "provenance", "body"}:
            raise ValueError("proposal needs exactly target, claim, test, reason, provenance, body")
        for k, n in (("target", 500), ("claim", 2000), ("test", 2000)):
            C._str(p[k], k, n)
        if not isinstance(p["reason"], str) or not C.CODE_RE.match(p["reason"]):
            raise ValueError("reason must be a lower-case code")
        C.check_json(p["body"])
        prov = p["provenance"]
        if not isinstance(prov, list) or not prov or len(prov) > 32:
            raise ValueError("provenance must list 1..32 evidence ids")
        ev = self.st["evidence"]
        if any(x not in ev for x in prov):
            raise ValueError("provenance must resolve to stored evidence")
        return C.most_restrictive(ev[x]["record"]["sensitivity"] for x in prov)

    # -- proposals and outcomes --

    def list_proposals(self, claim_by: str | None = None, max_sensitivity: str = "restricted") -> list:
        lim = C.SENSITIVITY.index(max_sensitivity)
        out = []
        for pid, p in sorted(self.st["proposals"].items()):
            if p["status"] not in ("pending", "claimed") or C.SENSITIVITY.index(p["sensitivity"]) > lim:
                continue
            if claim_by is not None:
                if p["status"] == "claimed" and p["claimed_by"] != claim_by:
                    continue
                p["status"], p["claimed_by"] = "claimed", claim_by
            out.append({k: p[k] for k in ("id", "target", "claim", "test", "reason", "provenance", "body",
                                          "sensitivity", "status", "created_tick", "expires_tick",
                                          "claimed_by")})
        return out

    def submit(self, lines: list, key: str) -> dict:
        rep = {"applied": 0, "duplicate": 0, "late": 0, "rejected": []}
        for line in lines:
            try:
                res = self._submit_one(line, key)
            except ValueError as e:
                oid = line.get("outcome", {}).get("proposal_id") if isinstance(line, dict) \
                    and isinstance(line.get("outcome"), dict) else None
                rep["rejected"].append({"proposal_id": oid, "reason": str(e)})
                self._suppress("outcome_rejected")
                continue
            rep[res] += 1
        return rep

    def _submit_one(self, line, key: str) -> str:
        if not isinstance(line, dict) or set(line) != {"outcome", "mac"}:
            raise ValueError("line must be {outcome, mac}")
        o, mac = line["outcome"], line["mac"]
        if not isinstance(mac, str) or not hmac.compare_digest(mac, sign_outcome(key, o) if isinstance(o, dict) else ""):
            raise ValueError("authentication failed (mac)")
        need = {"proposal_id", "disposition", "useful", "truth", "resolves_item", "evidence_ref", "revision"}
        if not isinstance(o, dict) or set(o) != need:
            raise ValueError(f"outcome needs exactly {sorted(need)}")
        if o["disposition"] not in DISPOSITIONS or o["truth"] not in TRUTH:
            raise ValueError("invalid disposition or truth")
        if o["useful"] not in (True, False, None) or type(o["resolves_item"]) is not bool:
            raise ValueError("useful must be true/false/null and resolves_item a bool")
        if o["resolves_item"] and o["useful"] is not True:
            raise ValueError("only a useful outcome may resolve an item")
        if o["disposition"] != "verified" and (o["useful"] is not None or o["truth"] != "unknown"):
            raise ValueError("only verified outcomes carry useful/truth")
        if o["disposition"] == "verified" and o["useful"] is None:
            raise ValueError("a verified outcome must say whether it was useful")
        C._int(o["revision"], "revision", 1, 1)
        C._str(o["evidence_ref"], "evidence_ref", 256)
        pid = o["proposal_id"]
        prefix = f"{self.st['agent_id']}.{self.st['instance_id']}."
        if not isinstance(pid, str) or not pid.startswith(prefix) or pid not in self.st["proposals"]:
            raise ValueError("unknown proposal for this agent instance")
        fp = _sha(o)
        p = self.st["proposals"][pid]
        prev = self.st["outcomes"].get(pid)
        if prev is not None:
            if prev == fp:
                return "duplicate"
            raise ValueError("conflict: a different outcome was already recorded for this proposal")
        self.st["outcomes"][pid] = fp
        if p["status"] == "expired":
            p["outcome"] = {**o, "late": True}
            return "late"
        if p["status"] not in ("pending", "claimed"):
            raise ValueError(f"proposal is {p['status']}")
        at = self.st["tick"] + 1
        p["status"], p["outcome"] = "closed", dict(o)
        self._route(p, {**o, "at": at})
        self.st["status"]["last_outcome"] = {"proposal_id": pid, "disposition": o["disposition"], "tick": at - 1}
        return "applied"

    def compact(self, keep_proposals: int = 200, keep_evidence: int | None = None) -> dict:
        """Bound state size by pruning oldest closed/expired proposals (and optionally
        oldest unreferenced evidence). Pending/claimed proposals are never dropped.

        A pre-compaction snapshot is taken first (same mechanism as component
        changes), so the pruned records stay auditable and rollback --to that
        generation restores them. Evidence referenced by a kept proposal, by a
        kept proposal's outcome, or transitively through evidence provenance
        is never dropped, even if that keeps more than keep_evidence."""
        C._int(keep_proposals, "keep_proposals", 0, 1_000_000)
        if keep_evidence is not None:
            C._int(keep_evidence, "keep_evidence", 0, 1_000_000)
        _snapshot(self.ws, self.st)
        props = self.st["proposals"]
        terminal = sorted(
            (p["created_tick"], pid) for pid, p in props.items()
            if p["status"] in ("closed", "expired")
        )
        drop_pids = [pid for _, pid in (terminal[:-keep_proposals] if keep_proposals else terminal)]
        for pid in drop_pids:
            props.pop(pid, None)
            self.st["outcomes"].pop(pid, None)
        if (self.st["status"].get("last_outcome") or {}).get("proposal_id") in drop_pids:
            self.st["status"]["last_outcome"] = None
        dropped_ev = 0
        if keep_evidence is not None and len(self.st["evidence"]) > keep_evidence:
            ev = self.st["evidence"]
            # Pin the provenance closure of everything kept: proposal
            # provenance, outcome evidence_refs that name local evidence,
            # and evidence->evidence provenance transitively.
            pinned = {eid for p in props.values() for eid in p.get("provenance", ())}
            pinned |= {p["outcome"]["evidence_ref"] for p in props.values()
                       if isinstance(p.get("outcome"), dict)
                       and p["outcome"].get("evidence_ref") in ev}
            by_seq = [eid for eid, _ in sorted(ev.items(), key=lambda x: x[1]["seq"])]
            # Newest unpinned evidence fills the remaining budget; its own
            # provenance closure is then pinned too (integrity over bound).
            room = max(keep_evidence - len(pinned & set(ev)), 0)
            keep = set(pinned) | set([e for e in by_seq if e not in pinned][-room:] if room else [])
            stack = [e for e in keep if e in ev]
            while stack:
                entry = ev[stack.pop()]
                rec = entry.get("record")
                prov = rec.get("provenance", ()) if isinstance(rec, dict) else entry.get("provenance", ())
                for eid in prov:
                    if eid in ev and eid not in keep:
                        keep.add(eid)
                        stack.append(eid)
            for eid in by_seq:
                if eid not in keep:
                    ev.pop(eid, None)
                    dropped_ev += 1
        return {"dropped_proposals": len(drop_pids), "kept_proposals": len(props),
                "dropped_evidence": dropped_ev, "kept_evidence": len(self.st["evidence"]),
                "snapshot": self.st["generation"]}

    def status(self) -> dict:
        props = self.st["proposals"].values()
        return {"agent_id": self.st["agent_id"], "instance_id": self.st["instance_id"],
                "runtime_version": self.st["runtime_version"], "generation": self.st.get("generation"),
                "tick": self.st["tick"], "evidence": len(self.st["evidence"]),
                "pending": sum(p["status"] in ("pending", "claimed") for p in props),
                "closed": sum(p["status"] == "closed" for p in props),
                "expired": sum(p["status"] == "expired" for p in props),
                "composition": self.st["composition"]["name"],
                "components": {cid: {"ref": c["ref"], **c["status"]} for cid, c in self.st["components"].items()},
                **{k: self.st["status"][k] for k in ("last_ok_tick", "last_error", "ticks", "last_outcome",
                                                     "suppressed")},
                "last_tick": (self.st["status"]["history"] or [None])[-1]}


def _validate_evidence(r) -> dict:
    need = {"id", "kind", "at", "sensitivity", "provenance", "body"}
    if not isinstance(r, dict) or set(r) != need:
        raise ValueError(f"evidence needs exactly {sorted(need)}")
    if not isinstance(r["id"], str) or not C.ID_RE.match(r["id"]):
        raise ValueError("id must match [A-Za-z0-9_.-]{1,96}")
    if r["kind"] not in ("evidence", "signal"):
        raise ValueError("kind must be evidence or signal")
    if not C._num(r["at"]):
        raise ValueError("at must be a finite number")
    if r["sensitivity"] not in C.SENSITIVITY:
        raise ValueError("invalid sensitivity")
    if not isinstance(r["provenance"], list) or len(r["provenance"]) > 32 or \
            not all(isinstance(x, str) and C.ID_RE.match(x) for x in r["provenance"]):
        raise ValueError("provenance must list up to 32 ids")
    if not isinstance(r["body"], dict):
        raise ValueError("body must be an object")
    C.check_json(r["body"])
    C.validate_payload(r["body"])
    return copy.deepcopy(r)


# ---- transactions -------------------------------------------------------------------------

def _open(root: str, agent: str):
    ws = Workspace(root, agent)
    ws.__enter__()
    try:
        st = ws.load()
        rt = Runtime(ws, st, ws.registry(st["registry_files"]))
    except Exception:
        ws.__exit__()
        raise
    return ws, rt


def transact(root: str, agent: str, cmd: str, fn):
    ws, rt = _open(root, agent)
    try:
        result = fn(rt)
        rt.save_components()
        ws.commit(rt.st, crash=_crash(cmd))
        return result
    finally:
        ws.__exit__()


def read_only(root: str, agent: str, fn):
    ws, rt = _open(root, agent)
    try:
        return fn(rt)
    finally:
        ws.__exit__()


def _snapshot(ws: Workspace, st: dict) -> None:
    gen = st["generation"]
    _write_atomic(ws.p("snapshots", f"gen-{gen:08d}.json"), _canon(st))
    snaps = sorted(os.listdir(ws.p("snapshots")))
    for old in snaps[:-SNAPSHOT_KEEP]:
        os.unlink(ws.p("snapshots", old))


def component_change(root: str, agent: str, action: str, comp_id: str, ref: str | None = None,
                     config: dict | None = None) -> dict:
    """add / replace / disable / enable / retire. Unrelated components keep their
    state; an added or replaced component starts fresh (explicit reset)."""

    def fn(rt: Runtime):
        _snapshot(rt.ws, rt.st)
        comp = copy.deepcopy(rt.st["composition"])
        entries = {c["id"]: c for c in comp["components"]}
        if action == "add":
            if comp_id in entries:
                raise AgentError(f"{comp_id} already exists")
            entry = {"id": comp_id, "component": ref, "config": config or {}, "enabled": True}
            comp["components"].append(entry)
        elif comp_id not in entries:
            raise AgentError(f"no component {comp_id}")
        elif action == "replace":
            entries[comp_id].update(component=ref, config=config or {})
        elif action in ("disable", "enable"):
            entries[comp_id]["enabled"] = action == "enable"
        elif action == "retire":
            comp["components"] = [c for c in comp["components"] if c["id"] != comp_id]
        else:
            raise AgentError(f"unknown action {action}")
        try:
            C.check_composition(comp, rt.reg)
        except ValueError as e:
            raise AgentError(f"change not admissible: {e}") from None
        rt.st["composition"] = comp
        if action in ("add", "replace"):
            rt.fresh_component(next(c for c in comp["components"] if c["id"] == comp_id))
        if action == "retire":
            rt.objs.pop(comp_id, None)
            rt.st["components"].pop(comp_id, None)
        return {"action": action, "component": comp_id, "snapshot": rt.st["generation"]}

    return transact(root, agent, "component", fn)


def rollback(root: str, agent: str, gen: int) -> dict:
    ws = Workspace(root, agent)
    with ws:
        path = ws.p("snapshots", f"gen-{gen:08d}.json")
        if not os.path.exists(path):
            raise AgentError(f"no snapshot for generation {gen}")
        cur = ws.load()
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
        body = {k: v for k, v in snap.items() if k != "checksum"}
        if snap.get("checksum") != _sha(body) or (snap["agent_id"], snap["instance_id"]) != \
                (cur["agent_id"], cur["instance_id"]):
            raise AgentError("snapshot invalid or from another agent")
        Runtime(ws, snap, ws.registry(snap["registry_files"]))      # must load cleanly
        snap["generation"] = cur["generation"]
        ws.commit(snap, crash=_crash("rollback"))
        return {"restored": gen, "generation": cur["generation"] + 1}


def register_component(root: str, agent: str, json_path: str) -> dict:
    def fn(rt: Runtime):
        # Validate manifest/factory and ref uniqueness before writing to ws/components.
        test_reg = rt.ws.registry(rt.st["registry_files"])
        test_reg.register_file(json_path)
        entry = _copy_component(rt.ws, json_path)
        reg = rt.ws.registry(rt.st["registry_files"] + [entry])
        rt.st["registry_files"].append(entry)
        rt.reg = reg
        return {"registered": entry["json"], "refs": reg.refs()}
    return transact(root, agent, "register", fn)


def export_composition(root: str, agent: str) -> dict:
    """Portable composition (no evidence, proposals, outcomes or learned state)."""
    return read_only(root, agent, lambda rt: copy.deepcopy(rt.st["composition"]))


# ---- CLI ---------------------------------------------------------------------------------

def _read_jsonl(path: str) -> list:
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"_malformed_line": n})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="noogenesis.agent", description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["init", "check", "ingest", "tick", "proposals", "submit", "status",
                                    "component", "register-component", "snapshots", "rollback",
                                    "export-composition", "compact", "sign"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--root", required=True)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--composition")
    ap.add_argument("--component-file", action="append", default=[])
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--until", type=int, help="tick until the agent's tick equals this (idempotent)")
    ap.add_argument("--claim")
    ap.add_argument("--max-sensitivity", default="restricted", choices=C.SENSITIVITY)
    ap.add_argument("--ref")
    ap.add_argument("--config", default="{}")
    ap.add_argument("--to", type=int)
    ap.add_argument("--keep-proposals", type=int, default=200)
    ap.add_argument("--keep-evidence", type=int, default=None)
    ap.add_argument("--instance-id", help="init only: reproduce or migrate an individual")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            with open(a.composition, encoding="utf-8") as f:
                out = init(a.root, a.agent, json.load(f), a.component_file, a.instance_id)
        elif a.cmd == "check":
            out = read_only(a.root, a.agent, lambda rt: {"ok": True, **C.check_composition(
                rt.st["composition"], rt.reg)})
        elif a.cmd == "ingest":
            out = transact(a.root, a.agent, "ingest", lambda rt: rt.ingest(_read_jsonl(a.args[0])))
        elif a.cmd == "tick":
            if not 1 <= a.n <= 10_000:
                raise AgentError("--n must be in 1..10000")
            if a.until is not None:
                out = []
                while True:                      # one transaction per tick: safe to kill and rerun
                    done = read_only(a.root, a.agent, lambda rt: rt.st["tick"] >= a.until)
                    if done:
                        break
                    out += transact(a.root, a.agent, "tick", lambda rt: [rt.tick()])
            else:
                out = transact(a.root, a.agent, "tick", lambda rt: [rt.tick() for _ in range(a.n)])
        elif a.cmd == "proposals":
            fn = lambda rt: rt.list_proposals(a.claim, a.max_sensitivity)     # noqa: E731
            out = transact(a.root, a.agent, "claim", fn) if a.claim else read_only(a.root, a.agent, fn)
        elif a.cmd == "submit":
            key = Workspace(a.root, a.agent).key()
            out = transact(a.root, a.agent, "submit", lambda rt: rt.submit(_read_jsonl(a.args[0]), key))
        elif a.cmd == "status":
            out = read_only(a.root, a.agent, lambda rt: rt.status())
        elif a.cmd == "component":
            out = component_change(a.root, a.agent, a.args[0], a.args[1], a.ref, json.loads(a.config))
        elif a.cmd == "register-component":
            out = register_component(a.root, a.agent, a.args[0])
        elif a.cmd == "snapshots":
            out = sorted(os.listdir(Workspace(a.root, a.agent).p("snapshots")))
        elif a.cmd == "rollback":
            out = rollback(a.root, a.agent, a.to)
        elif a.cmd == "export-composition":
            out = export_composition(a.root, a.agent)
        elif a.cmd == "compact":
            out = transact(a.root, a.agent, "compact",
                           lambda rt: rt.compact(a.keep_proposals, a.keep_evidence))
        else:                                       # sign: local helper for the trusted host process
            key = Workspace(a.root, a.agent).key()
            out = [{"outcome": o, "mac": sign_outcome(key, o)} for o in _read_jsonl(a.args[0])]
            print("\n".join(json.dumps(x, sort_keys=True) for x in out))
            return 0
    except (AgentError, ValueError, OSError) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
