import copy
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

from noogenesis.gbc import (GENERATORS, DueIndex, GenConfig, Ledger, Memory, MemoryItem,
                            RunState, RunStore, TickCost, VerifiedResult, decisions, make_history,
                            run_durable, run_memory, step)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_GENS = [g for g in GENERATORS if g not in ("none", "gbc_indexed")]


def contra(i=0, topic="t", created=-1, rev=1, text=None):
    return MemoryItem(f"c{i}", "contradiction", topic, text or f"claim {i}: A > B vs A < B",
                      created, (f"a{i}", f"b{i}"), revision=rev)


def vr(c, useful=True, at=None, ref=None, reporter="adjudicator", resolves=None):
    return VerifiedResult(c.attempt_id, useful, ref or f"ev:{c.attempt_id}", reporter,
                          c.tick + 1 if at is None else at,
                          resolves_item=useful if resolves is None else resolves)


class MemoryIdentity(unittest.TestCase):
    def test_validation(self):
        bad = [dict(kind="dream"), dict(text="  "), dict(id="has space"), dict(created_at=1.5),
               dict(revision=0), dict(needs_new_evidence=1), dict(evidence=("x",) * 17)]
        for b in bad:
            kw = dict(id="q1", kind="question", topic="t", text="why", created_at=0)
            kw.update(b)
            with self.assertRaises(ValueError, msg=b):
                MemoryItem(**kw)
        for b in (dict(k=1.0), dict(ttl=0), dict(max_attempts_per_item=0), dict(max_pending=0),
                  dict(cooldown=-1), dict(k=True)):
            with self.assertRaises(ValueError, msg=b):
                GenConfig(**b)
        for b in (dict(useful=1), dict(useful=False, resolves_item=True), dict(at=1.5)):
            kw = dict(attempt_id="x", useful=True, evidence_ref="e", reporter="r", at=1)
            kw.update(b)
            with self.assertRaises(ValueError, msg=b):
                VerifiedResult(**kw)

    def test_duplicate_storm_revision_conflict_and_lexical(self):
        m = Memory()
        self.assertEqual(m.add(contra()), "added")
        for _ in range(999):
            self.assertEqual(m.add(contra()), "duplicate")
        self.assertEqual(m.add(contra(text="changed")), "conflict")
        self.assertEqual(m.add(contra(text="changed", rev=2)), "revised")
        m.add(MemoryItem("q1", "question", "t", "Is  X > Y?", 0))
        m.add(MemoryItem("q2", "question", "t", "is x > y?", 0))
        m.add(MemoryItem("q3", "question", "t", "is x < y?", 0))
        self.assertEqual(len([i for i in m.items if i.startswith("q")]), 3)
        self.assertEqual(m.counts["lexical_duplicate_kept_separate"], 1)


class RevisionPolicy(unittest.TestCase):
    def test_revision_reopens_after_resolution_and_cap(self):
        m, led, cfg = Memory(), Ledger(), GenConfig(k=1, cooldown=0, max_attempts_per_item=1)
        m.add(contra())
        c = step("gbc", m, led, cfg, 0)[0]
        self.assertEqual(led.record_result(vr(c), 1, m), "useful")
        self.assertIn("c0", m.resolved)
        self.assertEqual(step("gbc", m, led, cfg, 2), [])
        m.add(contra(text="restated claim", rev=2))
        self.assertNotIn("c0", m.resolved)
        self.assertEqual(m.tombstones[0]["revision"], 1)
        c2 = step("gbc", m, led, cfg, 3)[0]
        self.assertEqual(c2.attempt_id, "run:c0:r2:a2")         # ids never reused
        self.assertEqual(led.record_result(vr(c2, useful=False), 4, m), "not_useful")
        self.assertEqual(step("gbc", m, led, cfg, 5), [])         # cap for r2
        m.add(contra(text="third", rev=3))
        self.assertEqual(len(step("gbc", m, led, cfg, 6)), 1)

    def test_pending_attempt_superseded_by_revision_and_delayed_result(self):
        m, led, cfg = Memory(), Ledger(), GenConfig(k=1)
        m.add(contra())
        c = step("gbc", m, led, cfg, 0)[0]
        m.add(contra(text="revised", rev=2))
        self.assertEqual(led.record_result(vr(c), 1, m), "superseded")
        self.assertNotIn("c0", m.resolved)
        c2 = step("gbc", m, led, cfg, 1)[0]
        self.assertEqual(c2.item_revision, 2)

    def test_suppression_survives_revision_and_cancels_pending(self):
        m, led, cfg = Memory(), Ledger(), GenConfig(k=1)
        m.add(contra())
        c = step("gbc", m, led, cfg, 0)[0]
        led.suppress("c0", "owner_paused", 1)
        self.assertEqual(led.attempts[c.attempt_id].status, "cancelled")
        self.assertEqual(led.record_result(vr(c, at=2), 2, m), "cancelled")
        m.add(contra(text="revised", rev=2))
        self.assertEqual(step("gbc", m, led, cfg, 3), [])
        led.unsuppress("c0")
        self.assertEqual(len(step("gbc", m, led, cfg, 4)), 1)


class ResultAdmission(unittest.TestCase):
    def setUp(self):
        self.m, self.led, self.cfg = Memory(), Ledger(), GenConfig(k=1, ttl=3)
        self.m.add(contra())
        self.c = step("gbc", self.m, self.led, self.cfg, 0)[0]

    def test_refusals(self):
        L, m, c = self.led, self.m, self.c
        self.assertEqual(L.record_result(vr(c, reporter="self"), 1, m), "untrusted")
        self.assertEqual(L.record_result(VerifiedResult(c.attempt_id, True, "", "adjudicator", 1), 1, m),
                         "no_evidence")
        other = VerifiedResult("other:c0:r1:a1", True, "e", "adjudicator", 1)
        self.assertEqual(L.record_result(other, 1, m), "foreign_or_malformed")
        self.assertEqual(L.record_result(vr(c, at=0), 1, m), "acausal")       # not after proposal
        self.assertEqual(L.record_result(vr(c, at=5), 1, m), "acausal")       # after now
        ghost = VerifiedResult("run:c0:r1:a9", True, "e", "adjudicator", 1)
        self.assertEqual(L.record_result(ghost, 1, m), "unknown_attempt")
        self.assertEqual(L.attempts[c.attempt_id].status, "pending")

    def test_idempotence_conflict_late(self):
        L, m, c = self.led, self.m, self.c
        self.assertEqual(L.record_result(vr(c, useful=False), 1, m), "not_useful")
        self.assertEqual(L.record_result(vr(c, useful=False), 2, m), "duplicate")
        self.assertEqual(L.record_result(vr(c, useful=True), 2, m), "conflict")
        m2, L2 = Memory(), Ledger()
        m2.add(contra())
        c2 = step("gbc", m2, L2, self.cfg, 0)[0]
        step("gbc", m2, L2, self.cfg, 4)                                     # expires
        self.assertEqual(L2.record_result(vr(c2, at=4), 4, m2), "late")
        self.assertEqual(L2.record_result(vr(c2, at=4), 4, m2), "duplicate")
        self.assertEqual(L2.record_result(vr(c2, at=4, ref="other"), 4, m2), "conflict")
        self.assertNotIn("c0", m2.resolved)

    def test_useful_without_resolution(self):
        L, m, c = self.led, self.m, self.c
        self.assertEqual(L.record_result(vr(c, resolves=False), 1, m), "useful")
        self.assertNotIn("c0", m.resolved)

    def test_unknown_after_retention(self):
        L, m, c = self.led, self.m, self.c
        L.record_result(vr(c, useful=False), 1, m)
        del L.attempts[c.attempt_id]                                          # trimmed
        self.assertEqual(L.record_result(vr(c, useful=False), 2, m), "unknown_after_retention")


class Generators(unittest.TestCase):
    def test_shared_admission_for_all_selectors(self):
        m = Memory()
        m.add(contra())
        for g in SCAN_GENS:
            led = Ledger()
            led.suppress("c0", "owner", 0)
            self.assertEqual(step(g, m, led, GenConfig(), 1), [], g)
        m = Memory()
        for i in range(10):
            m.add(contra(i))
        for g in SCAN_GENS:
            led = Ledger()
            n = sum(len(step(g, m, led, GenConfig(k=2, max_pending=3, ttl=50), t)) for t in range(5))
            self.assertEqual(n, 3, g)

    def test_no_future_items_or_evidence(self):
        m = Memory()
        m.add(MemoryItem("q1", "question", "t", "later", 50, stale_after=1))
        m.add(MemoryItem("f1", "failed_hypothesis", "u", "h", 0, needs_new_evidence=True))
        m.evidence_log["u"] = [30]
        for g in SCAN_GENS:
            out = step(g, m, Ledger(), GenConfig(k=5), 10)
            self.assertNotIn("q1", [c.item_id for c in out], g)
            if g in ("eligible_random", "gbc", "adaptive"):
                self.assertEqual(out, [], g)

    def test_adaptive_learns_away_from_unproductive_kind(self):
        m, led, cfg = Memory(), Ledger(), GenConfig(k=1, cooldown=0, ttl=50)
        for i in range(5):
            m.add(contra(i))
            m.add(MemoryItem(f"f{i}", "failed_hypothesis", "t", f"h {i}", -1))
        for t in range(0, 20, 2):
            for c in step("adaptive", m, led, cfg, t):
                led.record_result(vr(c, useful=c.kind == "failed_hypothesis", resolves=False), t + 1, m)
        self.assertGreater(led.kind_score("failed_hypothesis", 20), led.kind_score("contradiction", 20))
        self.assertEqual(step("adaptive", m, led, cfg, 21)[0].kind, "failed_hypothesis")

    def test_audit_sample_bypasses_eligibility(self):
        m = Memory()
        for i in range(30):
            m.add(MemoryItem(f"f{i:02d}", "failed_hypothesis", "t", f"h {i}", -1, after_tick=10 ** 6))
        m.add(contra())
        led = Ledger()
        reasons = []
        for t in range(0, 200, 10):
            for c in step("adaptive_audit", m, led, GenConfig(k=1, cooldown=0, ttl=1), t):
                reasons.append(c.reason)
                led.record_result(vr(c, useful=False), t + 1, m)
        self.assertIn("audit_sample", reasons)
        self.assertLessEqual(reasons.count("audit_sample"), 200 // 10)


class IndexEquivalence(unittest.TestCase):
    def _scenario(self, gen, seed):
        rng = random.Random(seed)
        m, _ = make_history(seed, "replay", 80)
        led, idx = Ledger(run_id="x"), DueIndex()
        cfg = GenConfig(k=2, max_pending=3, cooldown=4, ttl=4)
        log, tick, n = [], 0, 0
        pending = []
        while tick < 80:
            op = rng.random()
            if op < 0.1:
                n += 1
                m.add(MemoryItem(f"new{n}", rng.choice(["question", "failed_hypothesis"]), "topic001",
                                 f"new item {n}", tick, after_tick=tick + rng.randrange(5),
                                 stale_after=rng.choice([0, 3])))
            elif op < 0.15 and m.items:
                iid = sorted(m.items)[rng.randrange(len(m.items))]
                it = m.items[iid]
                m.add(MemoryItem(**{**it.content(), "evidence": tuple(it.evidence),
                                    "text": it.text + " (rev)", "revision": it.revision + 1}))
            elif op < 0.2:
                iid = sorted(m.items)[rng.randrange(len(m.items))]
                if iid in led.suppressed:
                    led.unsuppress(iid)
                else:
                    led.suppress(iid, "test", tick)
            elif op < 0.25:
                m.add_evidence(f"topic{rng.randrange(12):03d}", tick)
            for c in pending:
                if c.tick + 2 == tick:
                    led.record_result(vr(c, useful=rng.random() < 0.3, at=tick), tick, m)
            out = step(gen, m, led, cfg, tick, 0, idx if gen == "gbc_indexed" else None)
            pending += out
            log.append([(c.attempt_id, c.reason) for c in out])
            tick += rng.choice([1, 1, 1, 3])                      # skipped ticks
        return log

    def test_indexed_matches_scan_under_dynamic_changes(self):
        for seed in range(12):
            self.assertEqual(self._scenario("gbc", seed), self._scenario("gbc_indexed", seed), seed)

    def test_indexed_matches_on_fixtures(self):
        for h in ("replay", "frozen", "small-p0.25-m0.3"):
            for s in range(4):
                self.assertEqual(decisions(run_memory("gbc", s, h, 60)),
                                 decisions(run_memory("gbc_indexed", s, h, 60)))


class Runs(unittest.TestCase):
    def test_factorial_cells_share_items(self):
        a, _ = make_history(3, "large-p1.0-m0.0")
        b, _ = make_history(3, "large-p0.25-m0.3")
        self.assertEqual(a.to_dict()["items"], b.to_dict()["items"])
        f, _ = make_history(3, "frozen")
        self.assertTrue(all(t <= 0 for ts in f.evidence_log.values() for t in ts))

    def test_memory_not_mutated_by_generation_alone(self):
        mem, _ = make_history(3)
        snap = copy.deepcopy(mem.to_dict())
        led = Ledger()
        for t in range(30):
            step("gbc", mem, led, GenConfig(), t)
        self.assertEqual(mem.to_dict(), snap)

    def test_drain_leaves_nothing_outstanding(self):
        for g in GENERATORS:
            self.assertEqual(run_memory(g, 4, "replay", 40).stats.outstanding_at_end, 0, g)


class DurableState(unittest.TestCase):
    def test_missing_state_requires_create_and_binding(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "run.json")
            with self.assertRaises(FileNotFoundError):
                run_durable(p, "gbc", 1, ticks=10)
            run_durable(p, "gbc", 1, ticks=10, create=True)
            with self.assertRaises(ValueError):
                run_durable(p, "periodic", 1, ticks=10)
            with RunStore(p):
                with self.assertRaises(RuntimeError):
                    RunStore(p).__enter__()

    def test_adversarial_states_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "run.json")
            st = run_memory("gbc", 2, "replay", 12)
            st.ticks, st.drain = 30, st.drain                      # not finished: has pending work
            good = st.to_dict()
            st2 = RunState.from_dict(json.loads(json.dumps(good)))
            self.assertEqual(st2.to_dict(), good)
            a0 = next(iter(good["ledger"]["attempts"]))
            muts = [
                lambda x: x.update(fixture_version=2),
                lambda x: x.update(next_tick=x["next_tick"] + 5),
                lambda x: x["memory"].update(max_items=10),
                lambda x: x["memory"]["evidence_log"].update(t=[3, 1]),
                lambda x: x["memory"]["resolved"].update(zzz={"tick": 0, "attempt": "a", "revision": 1}),
                lambda x: x["ledger"]["attempts"][a0].update(item_revision=9),
                lambda x: x["ledger"]["items"].update(ghost=dict(x["ledger"]["items"]["c0000"])),
                lambda x: x["ledger"]["kind_stats"].update(dream=[1, 1, 1]),
                lambda x: x["ledger"].update(run_id="other"),
                lambda x: x["stats"].update(useful=-1),
                lambda x: x.update(queue=[[0, {}]]),
                lambda x: x["config"].update(k="2"),
            ]
            for i, mut in enumerate(muts):
                bad = json.loads(json.dumps(good))
                mut(bad)
                with self.assertRaises((ValueError, TypeError, KeyError), msg=i):
                    RunState.from_dict(bad)


class CrashRecovery(unittest.TestCase):
    def _cli(self, path, *extra):
        return subprocess.run([sys.executable, "-m", "noogenesis.gbc", path, "--seed", "5",
                               "--ticks", "30", "--create", *extra], cwd=ROOT,
                              capture_output=True, text=True)

    def test_sigkill_resume_equals_uninterrupted(self):
        with tempfile.TemporaryDirectory() as d:
            for gen in ("gbc", "gbc_indexed", "adaptive_audit"):
                ref = os.path.join(d, f"ref-{gen}.json")
                self.assertEqual(self._cli(ref, "--gen", gen).returncode, 0)
                with open(ref) as f:
                    want = json.load(f)
                for at in (0, 4, 17, 37):
                    for mode in ("before_replace", "after_replace"):
                        p = os.path.join(d, f"{gen}-{at}-{mode}.json")
                        r = self._cli(p, "--gen", gen, "--crash-at", str(at), "--crash-mode", mode)
                        self.assertEqual(r.returncode, -9, r.stderr)
                        r = self._cli(p, "--gen", gen)
                        self.assertEqual(r.returncode, 0, r.stderr)
                        with open(p) as f:
                            got = json.load(f)
                        want_cmp = json.loads(json.dumps(want))
                        if gen == "gbc_indexed":       # index rebuilt on restart: cost may differ
                            for x in (got, want_cmp):
                                for k in ("scanned", "work"):
                                    x["stats"].pop(k)
                                x["ledger"]["counts"] = {k: v for k, v in x["ledger"]["counts"].items()
                                                         if not k.startswith("suppressed_")}
                        self.assertEqual(got, want_cmp, (gen, at, mode))
                self.assertEqual([x for x in os.listdir(d) if ".tmp." in x], [])


if __name__ == "__main__":
    unittest.main()
