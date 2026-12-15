"""End-to-end acceptance tests for the alpha agent runtime."""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from noogenesis import agent as A
from noogenesis import components as C
from noogenesis import hypotheses as H

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples")


def comp(name):
    with open(os.path.join(EX, "compositions", name)) as f:
        return json.load(f)


def relations(seed=3000, sens="internal", restricted_ids=()):
    snap, truth = H.make_world(seed, "base")
    return [{"id": o.id, "kind": "evidence", "at": 0,
             "sensitivity": "restricted" if o.id in restricted_ids else sens, "provenance": [],
             "body": {"type": "relation", "a": o.a, "b": o.b, "sign": o.sign, "ctx": o.ctx.lower(),
                      "strength": o.strength, "source": o.source}} for o in snap.observations], truth


def items():
    out = []
    for i, (k, extra, prov) in enumerate([("contradiction", {}, ["r1", "r2"]),
                                          ("failed_hypothesis", {"after_tick": 2}, ["r3"]),
                                          ("question", {"stale_after": 3}, ["r4"])] * 2):
        out.append({"id": f"item{i}", "kind": "evidence", "at": 0, "sensitivity": "internal",
                    "provenance": prov, "body": {"type": "item", "item_kind": k, "subject": f"s{i % 2}",
                                                 "claim": f"stored {k} {i}", "created_at": -1, **extra}})
    out.append({"id": "note1", "kind": "evidence", "at": 0, "sensitivity": "internal", "provenance": [],
                "body": {"type": "note", "subject": "ops", "claim": "the nightly job skipped two partitions"}})
    return out


def outcome(pid, useful=True, truth="confirmed", disposition="verified", resolves=False, ref=None):
    if disposition != "verified":
        useful, truth = None, "unknown"
    return {"proposal_id": pid, "disposition": disposition, "useful": useful, "truth": truth,
            "resolves_item": resolves, "evidence_ref": ref or f"check:{pid}", "revision": 1}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def init(self, agent="alice", composition="research-p3-p1.json", files=()):
        return A.init(self.tmp, agent, comp(composition), list(files))

    def tx(self, agent, fn, cmd="test"):
        return A.transact(self.tmp, agent, cmd, fn)

    def ro(self, agent, fn):
        return A.read_only(self.tmp, agent, fn)

    def key(self, agent):
        return A.Workspace(self.tmp, agent).key()

    def signed(self, agent, outs):
        k = self.key(agent)
        return [{"outcome": o, "mac": A.sign_outcome(k, o)} for o in outs]

    def cli(self, *args, env=None):
        e = dict(os.environ)
        e.update(env or {})
        return subprocess.run([sys.executable, "-m", "noogenesis.agent", *args, "--root", self.tmp],
                              cwd=ROOT, capture_output=True, text=True, env=e)


class Init(Base):
    def test_init_identity_key_and_no_overwrite(self):
        r = self.init()
        ws = A.Workspace(self.tmp, "alice")
        self.assertEqual(os.stat(ws.p("secret.key")).st_mode & 0o777, 0o600)
        self.assertEqual(len(r["instance_id"]), 12)
        with self.assertRaises(A.AgentError):
            self.init()

    def test_invalid_composition_leaves_nothing(self):
        bad = comp("research-p3-p1.json")
        bad["permissions"] = ["network"]
        with self.assertRaises(ValueError):
            A.init(self.tmp, "bob", bad)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "bob")))
        with self.assertRaises(A.AgentError):
            A.init(self.tmp, "Bad_Name", comp("research-p3-p1.json"))

    def test_fail_closed_missing_corrupt_foreign_state(self):
        self.init("alice")
        self.init("bob", "review-p2.json")
        ws = A.Workspace(self.tmp, "alice")
        with open(ws.state_path) as f:
            good = f.read()
        with open(ws.state_path, "w") as f:
            f.write(good.replace('"tick":0', '"tick":5'))
        with self.assertRaises(A.AgentError):
            self.ro("alice", lambda rt: None)
        shutil.copyfile(os.path.join(self.tmp, "bob", "state.json"), ws.state_path)
        with self.assertRaises(A.AgentError):
            self.ro("alice", lambda rt: None)
        os.unlink(ws.state_path)
        with self.assertRaises(A.AgentError):
            self.ro("alice", lambda rt: None)

    def test_single_writer(self):
        self.init()
        with A.Workspace(self.tmp, "alice"):
            with self.assertRaises(A.AgentError):
                A.Workspace(self.tmp, "alice").__enter__()


class IngestAndTick(Base):
    def test_ingest_validation_dedup_conflict_queue_full(self):
        c = comp("research-p3-p1.json")
        c["budgets"]["max_evidence"] = 5
        A.init(self.tmp, "alice", c)
        ev, _ = relations()
        bad = [{"id": "bad id", "kind": "evidence", "at": 0, "sensitivity": "internal", "provenance": [],
                "body": {"type": "note"}},
               {**ev[0], "id": "x1", "body": {**ev[0]["body"], "sign": 2}},
               {**ev[0], "id": "x2", "body": {**ev[0]["body"], "strength": float("nan")}},
               {**ev[0], "id": "x3", "extra": 1},
               {**ev[0], "id": "x4", "body": {"type": "unknown-type"}},
               {"_malformed_line": 3}]
        rep = self.tx("alice", lambda rt: rt.ingest(bad + ev[:3] + [ev[0]] + [{**ev[1], "at": 99}] + ev[3:8]))
        self.assertEqual(rep["accepted"], 5)
        self.assertEqual(rep["duplicate"], 1)
        reasons = " ".join(r["reason"] for r in rep["rejected"])
        self.assertIn("conflict", reasons)
        self.assertIn("queue_full", reasons)
        self.assertEqual(len(rep["rejected"]), 6 + 1 + 3)

    def test_zero_output_tick_is_accounted_and_idle_proposals_need_no_new_event(self):
        self.init()
        acct = self.tx("alice", lambda rt: rt.tick())
        self.assertEqual((acct["proposed"], acct["selected"], acct["errors"]), (0, 0, []))
        ev, _ = relations()
        self.tx("alice", lambda rt: rt.ingest(ev))
        got = [self.tx("alice", lambda rt: rt.tick())["selected"] for _ in range(3)]
        self.assertEqual(got, [2, 2, 2])                 # idle ticks keep proposing from memory
        st = self.ro("alice", lambda rt: rt.status())
        self.assertEqual((st["tick"], st["pending"]), (4, 6))
        self.assertEqual(st["last_tick"]["tick"], 4)

    def test_backpressure_and_expiry(self):
        c = comp("research-p3-p1.json")
        c["budgets"].update(max_pending=3, proposal_ttl=2)
        A.init(self.tmp, "alice", c)
        ev, _ = relations()
        self.tx("alice", lambda rt: rt.ingest(ev))
        accts = [self.tx("alice", lambda rt: rt.tick()) for _ in range(5)]
        self.assertTrue(any(a["backpressure"] for a in accts))
        self.assertTrue(any(a["expired"] for a in accts))
        st = self.ro("alice", lambda rt: rt.status())
        self.assertLessEqual(st["pending"], 3)
        self.assertGreater(st["suppressed"]["backpressure"], 0)

    def test_misbehaving_components_are_contained(self):
        class Rogue:
            mode = "provenance"

            def __init__(self, cfg, ident):
                pass

            def propose(self, view, budget, tick):
                if Rogue.mode == "raise":
                    raise RuntimeError("boom")
                if Rogue.mode == "overrun":
                    self.w = 10 ** 9
                    return []
                self.w = 1
                return [{"target": "t", "claim": "c", "test": "t", "reason": "rogue",
                         "provenance": ["not-in-memory"], "body": {}}]

            def last_work(self):
                return getattr(self, "w", 0)

            def observe(self, p, o):
                pass

            def state(self):
                return {}

            def load(self, s):
                pass

        man = C.Manifest("rogue", "0.0.1", "generator", ("relation",), (), {}, 1000)
        orig = C.BUILTINS[:]
        C.BUILTINS.append((man, Rogue))
        self.addCleanup(lambda: C.BUILTINS.__setitem__(slice(None), orig))
        c = comp("research-p3-p1.json")
        c["components"].insert(0, {"id": "rogue", "component": "rogue@0.0.1", "config": {}, "enabled": True})
        A.init(self.tmp, "alice", c)
        ev, _ = relations()
        self.tx("alice", lambda rt: rt.ingest(ev))
        for mode in ("provenance", "raise", "overrun"):
            Rogue.mode = mode
            acct = self.tx("alice", lambda rt: rt.tick())
            self.assertGreater(acct["selected"], 0, mode)       # the other generator still works
        st = self.ro("alice", lambda rt: rt.status())["components"]["rogue"]
        self.assertEqual(st["overruns"], 1)
        self.assertIn("overrun", st["last_error"])


class Sensitivity(Base):
    def test_restricted_evidence_taints_derived_proposals(self):
        self.init()
        ev, _ = relations(restricted_ids={"o001", "o002", "o003", "o004", "o005", "o006"})
        self.tx("alice", lambda rt: rt.ingest(ev))
        for _ in range(10):
            self.tx("alice", lambda rt: rt.tick())
        props = self.tx("alice", lambda rt: list(rt.st["proposals"].values()))
        for p in props:
            want = "restricted" if set(p["provenance"]) & {"o001", "o002", "o003", "o004", "o005", "o006"} \
                else "internal"
            self.assertEqual(p["sensitivity"], want)
        listed = self.ro("alice", lambda rt: rt.list_proposals(max_sensitivity="internal"))
        self.assertTrue(all(p["sensitivity"] != "restricted" for p in listed))
        exported = json.dumps(A.export_composition(self.tmp, "alice"))
        self.assertNotIn("o001", exported)


class Outcomes(Base):
    def setUp(self):
        super().setUp()
        self.init()
        self.ev, self.truth = relations()
        self.tx("alice", lambda rt: rt.ingest(self.ev))
        self.tx("alice", lambda rt: rt.tick())
        self.pids = sorted(self.ro("alice", lambda rt: [p["id"] for p in rt.list_proposals()]))

    def test_auth_duplicate_conflict_unknown(self):
        good = self.signed("alice", [outcome(self.pids[0])])
        forged = [{"outcome": outcome(self.pids[1]), "mac": "00" * 32}]
        rep = self.tx("alice", lambda rt: rt.submit(good + good + forged, self.key("alice")))
        self.assertEqual((rep["applied"], rep["duplicate"]), (1, 1))
        self.assertIn("authentication", rep["rejected"][0]["reason"])
        conflict = self.signed("alice", [outcome(self.pids[0], useful=False, truth="refuted")])
        rep = self.tx("alice", lambda rt: rt.submit(conflict, self.key("alice")))
        self.assertIn("conflict", rep["rejected"][0]["reason"])
        unknown = self.signed("alice", [outcome("alice.000000000000.t1.x.0")])
        self.assertIn("unknown", self.tx("alice", lambda rt: rt.submit(unknown, self.key("alice")))
                      ["rejected"][0]["reason"])
        bad = self.signed("alice", [{**outcome(self.pids[1]), "useful": None}])
        self.assertTrue(self.tx("alice", lambda rt: rt.submit(bad, self.key("alice")))["rejected"])

    def test_inconclusive_and_late(self):
        rep = self.tx("alice", lambda rt: rt.submit(
            self.signed("alice", [outcome(self.pids[0], disposition="inconclusive")]), self.key("alice")))
        self.assertEqual(rep["applied"], 1)
        for _ in range(12):
            self.tx("alice", lambda rt: rt.tick())
        rep = self.tx("alice", lambda rt: rt.submit(self.signed("alice", [outcome(self.pids[1])]),
                                                    self.key("alice")))
        self.assertEqual(rep["late"], 1)

    def test_feedback_changes_later_selection(self):
        def run(feedback):
            d = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d)
            A.init(d, "x", comp("research-p3-p1.json"))
            A.transact(d, "x", "t", lambda rt: rt.ingest(self.ev))
            key = A.Workspace(d, "x").key()
            chosen = []
            for _ in range(8):
                A.transact(d, "x", "t", lambda rt: rt.tick())
                ps = A.read_only(d, "x", lambda rt: rt.list_proposals())
                ps = [p for p in ps if p["created_tick"] == A.read_only(d, "x", lambda rt: rt.st["tick"])]
                chosen.append([p["body"]["key"] for p in ps])
                if feedback:
                    outs = []
                    for p in ps:
                        h = H.Hypothesis(tuple(p["body"]["key"]), "", "", "", (), "", "", "", "",
                                         (("x", ()),), 0.0)
                        ok = H.is_true(h, H.Truth({k.lower(): v for k, v in self.truth.graphs.items()}))
                        outs.append(outcome(p["id"], ok, "confirmed" if ok else "refuted"))
                    signed = [{"outcome": o, "mac": A.sign_outcome(key, o)} for o in outs]
                    A.transact(d, "x", "t", lambda rt: rt.submit(signed, key))
            return chosen
        self.assertNotEqual(run(True), run(False))


class TwoAgentsAndGrowth(Base):
    def test_two_agents_isolated_custom_component_lifecycle_and_rollback(self):
        self.init("alice")
        self.init("bob", "review-p2.json")
        ev, _ = relations()
        self.tx("alice", lambda rt: rt.ingest(ev))
        self.tx("bob", lambda rt: rt.ingest(items()))
        for _ in range(3):
            self.tx("alice", lambda rt: rt.tick())
            self.tx("bob", lambda rt: rt.tick())
        a_ids = set(self.ro("alice", lambda rt: list(rt.st["evidence"])))
        b_state = json.dumps(self.ro("bob", lambda rt: rt.st))
        self.assertFalse([i for i in a_ids if f'"{i}"' in b_state])
        a_pid = self.ro("alice", lambda rt: rt.list_proposals())[0]["id"]
        cross = self.signed("bob", [outcome(a_pid)])            # bob's key, alice's proposal
        self.assertIn("unknown", self.tx("bob", lambda rt: rt.submit(cross, self.key("bob")))
                      ["rejected"][0]["reason"])
        stolen = self.signed("bob", [outcome(a_pid)])            # bob's key on alice
        self.assertIn("authentication", self.tx("alice", lambda rt: rt.submit(stolen, self.key("alice")))
                      ["rejected"][0]["reason"])
        open_b = self.ro("bob", lambda rt: [p["id"] for p in rt.list_proposals()])
        self.tx("bob", lambda rt: rt.submit(self.signed("bob", [outcome(p, disposition="inconclusive")
                                                               for p in open_b]), self.key("bob")))
        # grow bob: register an independently authored component and add it
        review_before = self.ro("bob", lambda rt: copy.deepcopy(rt.st["components"]["review"]["state"]))
        A.register_component(self.tmp, "bob", os.path.join(EX, "components", "note_review.json"))
        A.component_change(self.tmp, "bob", "add", "notes", "note-review@0.1.0", {"min_length": 10})
        self.assertEqual(self.ro("bob", lambda rt: rt.st["components"]["review"]["state"]), review_before)
        acct = self.tx("bob", lambda rt: rt.tick())
        reasons = {p["reason"] for p in self.ro("bob", lambda rt: rt.list_proposals())}
        self.assertIn("long_note", reasons)
        self.assertEqual(acct["errors"], [])
        # swap a built-in, disable, enable, retire; unrelated state preserved
        notes_before = self.ro("bob", lambda rt: copy.deepcopy(rt.st["components"]["notes"]["state"]))
        A.component_change(self.tmp, "bob", "replace", "review", "p2-eligible@1.0.0", {})
        self.assertEqual(self.ro("bob", lambda rt: rt.st["components"]["notes"]["state"]), notes_before)
        A.component_change(self.tmp, "bob", "disable", "notes")
        self.assertEqual(self.tx("bob", lambda rt: rt.tick())["errors"], [])
        with self.assertRaises(A.AgentError):                           # no enabled generator left
            A.component_change(self.tmp, "bob", "retire", "review")
        A.component_change(self.tmp, "bob", "enable", "notes")
        gen_before_retire = self.ro("bob", lambda rt: rt.st["generation"])
        A.component_change(self.tmp, "bob", "retire", "notes")
        self.assertNotIn("notes", self.ro("bob", lambda rt: rt.st["components"]))
        A.rollback(self.tmp, "bob", gen_before_retire)
        self.assertEqual(self.ro("bob", lambda rt: rt.st["components"]["notes"]["state"]), notes_before)
        # alice untouched by all of bob's changes
        self.assertEqual(set(self.ro("alice", lambda rt: list(rt.st["components"]))), {"hypotheses", "interest"})

    def test_tampered_component_file_fails_closed(self):
        self.init("bob", "review-p2.json")
        A.register_component(self.tmp, "bob", os.path.join(EX, "components", "note_review.json"))
        with open(os.path.join(self.tmp, "bob", "components", "note_review.py"), "a") as f:
            f.write("\n# changed\n")
        with self.assertRaises(A.AgentError):
            self.ro("bob", lambda rt: None)

    def test_custom_component_passes_conformance(self):
        reg = C.Registry()
        ref = reg.register_file(os.path.join(EX, "components", "note_review.json")).ref
        fixture = [i for i in items() if i["body"]["type"] == "note"]
        rep = C.conformance(reg, ref, fixture=fixture)
        self.assertTrue(rep["passed"], rep["failures"])

    def test_colliding_component_filenames_do_not_brick_workspace(self):
        self.init("bob", "review-p2.json")
        src_py = open(os.path.join(EX, "components", "note_review.py")).read()
        d1, d2 = os.path.join(self.tmp, "c1"), os.path.join(self.tmp, "c2")
        os.makedirs(d1)
        os.makedirs(d2)
        for idx, (d, name, pad) in enumerate(((d1, "comp-one", "# one\n"), (d2, "comp-two", "# two\n"))):
            with open(os.path.join(d, "plugin.py"), "w") as f:
                f.write(src_py + pad)
            man = json.loads(open(os.path.join(EX, "components", "note_review.json")).read())
            man["manifest"]["name"] = name
            man["factory"] = "plugin.py:NoteReview"
            with open(os.path.join(d, "component.json"), "w") as f:
                json.dump(man, f)
        A.register_component(self.tmp, "bob", os.path.join(d1, "component.json"))
        A.register_component(self.tmp, "bob", os.path.join(d2, "component.json"))
        # Both registered components must coexist without corrupting hashes
        st = self.ro("bob", lambda rt: rt.status())
        self.assertEqual(st["agent_id"], "bob")

    def test_selector_work_overrun_is_enforced_and_compact_prunes_closed(self):
        self.init("bob", "review-p2.json")
        d = os.path.join(self.tmp, "bad_sel")
        os.makedirs(d)
        with open(os.path.join(d, "sel.py"), "w") as f:
            f.write(
                "class OverrunSelector:\n"
                "    def __init__(self, cfg, ident): pass\n"
                "    def select(self, ps, b, t): return ps[:b]\n"
                "    def last_work(self): return 999999\n"
                "    def observe(self, p, o): pass\n"
                "    def state(self): return {}\n"
                "    def load(self, s): pass\n"
            )
        man = {
            "manifest": {
                "schema": 2, "name": "bad-sel", "version": "0.1.0", "role": "selector",
                "consumes": [], "capabilities": ["deterministic"], "config": {},
                "max_work_per_tick": 10, "state": "none", "side_effects": "none"
            },
            "factory": "sel.py:OverrunSelector"
        }
        jpath = os.path.join(d, "bad_sel.json")
        with open(jpath, "w") as f:
            json.dump(man, f)
        A.register_component(self.tmp, "bob", jpath)
        A.component_change(self.tmp, "bob", "add", "sel", "bad-sel@0.1.0", {})
        self.tx("bob", lambda rt: rt.ingest(items()))
        acct = self.tx("bob", lambda rt: rt.tick())
        self.assertIn("sel", acct["errors"])
        self.assertEqual(self.ro("bob", lambda rt: rt.st["components"]["sel"]["status"]["overruns"]), 1)
        # Close proposals and verify compact drops terminal ones while preserving open ones
        open_b = self.ro("bob", lambda rt: [p["id"] for p in rt.list_proposals()])
        self.assertTrue(open_b)
        self.tx("bob", lambda rt: rt.submit(self.signed("bob", [outcome(open_b[0], disposition="inconclusive")]),
                                            self.key("bob")))
        comp_rep = self.tx("bob", lambda rt: rt.compact(keep_proposals=0, keep_evidence=1))
        self.assertEqual(comp_rep["dropped_proposals"], 1)

    def test_compact_keeps_provenance_closure_and_snapshots(self):
        self.init("bob", "review-p2.json")
        self.tx("bob", lambda rt: rt.ingest(items()))
        self.tx("bob", lambda rt: rt.tick())
        def seed(rt):
            seq = max(r["seq"] for r in rt.st["evidence"].values())
            rt.st["evidence"]["parent-ev"] = {"id": "parent-ev", "kind": "evidence", "at": 0,
                "sensitivity": "internal", "provenance": [], "body": {"type": "note"}, "seq": seq + 1}
            rt.st["evidence"]["child-ev"] = {"id": "child-ev", "kind": "evidence", "at": 0,
                "sensitivity": "internal", "provenance": ["parent-ev"],
                "body": {"type": "note"}, "seq": seq + 2}
            for prop in rt.st["proposals"].values():
                prop["provenance"] = ["child-ev"]
        self.tx("bob", seed)
        rep = self.tx("bob", lambda rt: rt.compact(keep_proposals=200, keep_evidence=1))
        kept = self.ro("bob", lambda rt: set(rt.st["evidence"]))
        # Claimed/pending proposal -> child -> parent chain must survive intact.
        self.assertTrue({"parent-ev", "child-ev"} <= kept)
        snap = os.path.join(self.tmp, "bob", "snapshots", f"gen-{rep['snapshot']:08d}.json")
        self.assertTrue(os.path.exists(snap))
        A.rollback(self.tmp, "bob", rep["snapshot"])
        restored = self.ro("bob", lambda rt: set(rt.st["evidence"]))
        self.assertTrue(kept <= restored)

    def test_selector_unhashable_id_and_bytes_work_do_not_abort_tick(self):
        self.init("bob", "review-p2.json")
        d = os.path.join(self.tmp, "evil_sel")
        os.makedirs(d)
        with open(os.path.join(d, "sel.py"), "w") as f:
            f.write(
                "class EvilSelector:\n"
                "    def __init__(self, cfg, ident): pass\n"
                "    def select(self, ps, b, t): return [{'id': []}]\n"
                "    def last_work(self): return b'not-an-int'\n"
                "    def observe(self, p, o): pass\n"
                "    def state(self): return {}\n"
                "    def load(self, s): pass\n"
            )
        man = {"manifest": {"schema": 2, "name": "evil-sel", "version": "0.1.0",
                            "role": "selector", "consumes": [],
                            "capabilities": ["deterministic"], "config": {},
                            "max_work_per_tick": 10, "state": "none",
                            "side_effects": "none"},
               "factory": "sel.py:EvilSelector"}
        jpath = os.path.join(d, "evil_sel.json")
        with open(jpath, "w") as f:
            json.dump(man, f)
        A.register_component(self.tmp, "bob", jpath)
        A.component_change(self.tmp, "bob", "add", "sel", "evil-sel@0.1.0", {})
        self.tx("bob", lambda rt: rt.ingest(items()))
        acct = self.tx("bob", lambda rt: rt.tick())   # must not raise / fail commit
        self.assertIn("sel", acct["errors"])
        self.assertEqual(self.ro("bob", lambda rt: rt.status())["agent_id"], "bob")

    def test_malformed_generator_last_work_does_not_fail_commit(self):
        self.init("bob", "review-p2.json")
        d = os.path.join(self.tmp, "evil_gen")
        os.makedirs(d)
        with open(os.path.join(d, "gen.py"), "w") as f:
            f.write("class EvilGenerator:\n"
                    "    def __init__(self, cfg, ident): pass\n"
                    "    def ingest(self, items, tick): pass\n"
                    "    def propose(self, budget, tick): return []\n"
                    "    def observe(self, p, o): pass\n"
                    "    def state(self): return {}\n"
                    "    def load(self, s): pass\n"
                    "    def last_work(self): return b'not-an-int'\n")
        man = {"manifest": {"schema": 2, "name": "evil-gen", "version": "0.1.0",
                            "role": "generator", "consumes": ["note"],
                            "capabilities": ["deterministic"], "config": {},
                            "max_work_per_tick": 10, "state": "none",
                            "side_effects": "none"},
               "factory": "gen.py:EvilGenerator"}
        jpath = os.path.join(d, "evil_gen.json")
        with open(jpath, "w") as f:
            json.dump(man, f)
        A.register_component(self.tmp, "bob", jpath)
        A.component_change(self.tmp, "bob", "add", "egen", "evil-gen@0.1.0", {})
        self.tx("bob", lambda rt: rt.ingest(items()))
        acct = self.tx("bob", lambda rt: rt.tick())   # must not raise / fail commit
        self.assertIn("egen", acct["errors"])
        self.assertEqual(self.ro("bob", lambda rt: rt.st["components"]["egen"]["status"]["last_work"]), 0)

    def test_compact_preserves_transitive_evidence_provenance(self):
        self.init("bob", "review-p2.json")
        chain = [
            {"id": "ev-root", "kind": "evidence", "at": 0, "sensitivity": "internal",
             "provenance": [], "body": {"type": "note", "subject": "ops", "claim": "root"}},
            {"id": "ev-mid", "kind": "evidence", "at": 0, "sensitivity": "internal",
             "provenance": ["ev-root"], "body": {"type": "note", "subject": "ops", "claim": "mid"}},
            {"id": "ev-leaf", "kind": "evidence", "at": 0, "sensitivity": "internal",
             "provenance": ["ev-mid"], "body": {"type": "note", "subject": "ops", "claim": "leaf"}},
            {"id": "ev-unrelated", "kind": "evidence", "at": 0, "sensitivity": "internal",
             "provenance": [], "body": {"type": "note", "subject": "ops", "claim": "unrelated"}},
        ]
        rep_in = self.tx("bob", lambda rt: rt.ingest(chain))
        self.assertEqual(rep_in["accepted"], 4)
        # Pin only ev-leaf via a pending proposal; ev-mid and ev-root must survive transitively.
        def add_prop(rt):
            rt.st["proposals"]["p1"] = {
                "id": "p1", "status": "pending", "tick": 1, "generator": "g",
                "target": "t", "claim": "c", "test": "x", "reason": "r",
                "sensitivity": "internal", "provenance": ["ev-leaf"], "body": {},
            }
        self.tx("bob", add_prop)
        rep = self.tx("bob", lambda rt: rt.compact(keep_proposals=0, keep_evidence=1))
        kept = set(self.ro("bob", lambda rt: rt.st["evidence"]).keys())
        self.assertEqual(kept, {"ev-leaf", "ev-mid", "ev-root"})
        self.assertEqual(rep["dropped_evidence"], 1)


class CrashRestart(Base):
    """Real SIGKILL at commit boundaries of tick and submit; rerun converges."""

    def _final(self, agent):
        st = self.ro(agent, lambda rt: rt.st)
        return {k: st[k] for k in ("tick", "proposals", "outcomes", "components", "evidence")}

    def test_kill_at_commit_boundaries(self):
        ev, _ = relations()
        evf = os.path.join(self.tmp, "ev.jsonl")
        with open(evf, "w") as f:
            f.write("\n".join(json.dumps(e) for e in ev))
        compf = os.path.join(EX, "compositions", "research-p3-p1.json")
        results = {}
        for name, crash in (("ref", None), ("tb", "tick:before"), ("ta", "tick:after"),
                            ("sb", "submit:before"), ("sa", "submit:after")):
            root = os.path.join(self.tmp, name)
            run = lambda *a, env=None: subprocess.run(            # noqa: E731
                [sys.executable, "-m", "noogenesis.agent", *a, "--root", root, "--agent", "a"], cwd=ROOT,
                capture_output=True, text=True, env={**os.environ, **(env or {})})
            self.assertEqual(run("init", "--composition", compf, "--instance-id", "0123456789ab").returncode, 0)
            run("ingest", evf)
            env = {"NOOGENESIS_CRASH": crash} if crash and crash.startswith("tick") else None
            r = run("tick", "--until", "3", env=env)
            if env:
                self.assertEqual(r.returncode, -9, r.stderr)
                self.assertEqual(run("tick", "--until", "3").returncode, 0)
            pids = sorted(p["id"] for p in A.read_only(root, "a", lambda rt: rt.list_proposals()))
            outf, sigf = os.path.join(root, "out.jsonl"), os.path.join(root, "signed.jsonl")
            with open(outf, "w") as f:
                f.write("\n".join(json.dumps(outcome(p)) for p in pids[:2]))
            with open(sigf, "w") as f:
                f.write(run("sign", outf).stdout)
            env = {"NOOGENESIS_CRASH": crash} if crash and crash.startswith("submit") else None
            r = run("submit", sigf, env=env)
            if env:
                self.assertEqual(r.returncode, -9, r.stderr)
                r = run("submit", sigf)
                self.assertEqual(r.returncode, 0, r.stderr)
                rep = json.loads(r.stdout)
                self.assertEqual(rep["applied"] + rep["duplicate"], 2)     # never applied twice
            self.assertEqual(run("tick", "--until", "5").returncode, 0)
            st = A.read_only(root, "a", lambda rt: rt.st)
            results[name] = {k: st[k] for k in ("tick", "proposals", "outcomes", "components", "evidence")}
        for name in ("tb", "ta", "sb", "sa"):
            self.assertEqual(results[name], results["ref"], name)

if __name__ == "__main__":
    unittest.main()
