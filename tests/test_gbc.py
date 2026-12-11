import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

from noogenesis.gbc import (GENERATORS, DueIndex, GenConfig, Ledger, Memory, MemoryItem,
                            RunState, RunStore, TickCost, make_history, run_durable, run_memory,
                            step)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def contra(i=0, topic="t", created=-1, rev=1, text=None):
    return MemoryItem(f"c{i}", "contradiction", topic, text or f"claim {i}: A > B vs A < B",
                      created, (f"a{i}", f"b{i}"), revision=rev)


class MemoryIdentity(unittest.TestCase):
    def test_validation(self):
        bad = [dict(kind="dream"), dict(text="  "), dict(id="has space"), dict(created_at=1.5),
               dict(revision=0), dict(needs_new_evidence=1), dict(evidence=("x",) * 17)]
        for b in bad:
            kw = dict(id="q1", kind="question", topic="t", text="why", created_at=0)
            kw.update(b)
            with self.assertRaises(ValueError, msg=b):
                MemoryItem(**kw)
        with self.assertRaises(ValueError):
            MemoryItem("c1", "contradiction", "t", "x", 0, ("only-one",))
        for b in (dict(k=1.0), dict(ttl=0), dict(max_attempts_per_item=0), dict(max_pending=0),
                  dict(cooldown=-1), dict(k=True)):
            with self.assertRaises(ValueError, msg=b):
                GenConfig(**b)

    def test_duplicate_storm_revision_conflict_and_lexical(self):
        m = Memory()
        self.assertEqual(m.add(contra()), "added")
        for _ in range(999):
            self.assertEqual(m.add(contra()), "duplicate")
        self.assertEqual(m.add(contra(text="changed")), "conflict")
        self.assertEqual(m.add(contra(text="changed", rev=2)), "revised")
        self.assertEqual(m.items["c0"].text, "changed")
        m.add(MemoryItem("q1", "question", "t", "Is  X > Y?", 0))
        m.add(MemoryItem("q2", "question", "t", "is x > y?", 0))
        m.add(MemoryItem("q3", "question", "t", "is x < y?", 0))
        self.assertEqual(len([i for i in m.items if i.startswith("q")]), 3)   # never merged
        self.assertEqual(m.counts["lexical_duplicate_kept_separate"], 1)        # only q2 vs q1

    def test_memory_bound(self):
        m = Memory(max_items=2)
        m.add(contra(0))
        m.add(contra(1))
        with self.assertRaises(OverflowError):
            m.add(contra(2))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.m = Memory()
        self.m.add(contra())
        self.cfg = GenConfig(k=1, cooldown=10, ttl=3, max_attempts_per_item=2)

    def test_attempt_ids_unique_and_bound_to_revision(self):
        led = Ledger()
        c1 = step("gbc", self.m, led, self.cfg, 0)[0]
        self.assertEqual(c1.attempt_id, "c0#a1")
        self.assertEqual((c1.item_revision, c1.spec), (1, self.m.items["c0"].text))
        self.assertIn("a0", c1.provenance)
        self.assertEqual(led.record_result(c1.attempt_id, False, 2, self.m), "not_useful")
        c2 = step("gbc", self.m, led, self.cfg, 10)[0]
        self.assertEqual(c2.attempt_id, "c0#a2")

    def test_results_idempotent_conflict_unknown_late(self):
        led = Ledger()
        c = step("gbc", self.m, led, self.cfg, 0)[0]
        self.assertEqual(led.record_result("nope", True, 1, self.m), "unknown_attempt")
        self.assertEqual(led.record_result(c.attempt_id, False, 1, self.m, "r"), "not_useful")
        self.assertEqual(led.record_result(c.attempt_id, False, 1, self.m, "r"), "duplicate")
        self.assertEqual(led.record_result(c.attempt_id, True, 1, self.m, "r2"), "conflict")
        self.assertNotIn("c0", self.m.resolved)
        led2 = Ledger()
        c = step("gbc", self.m, led2, self.cfg, 0)[0]
        self.assertEqual(led2.record_result(c.attempt_id, True, 9, self.m), "late")
        self.assertNotIn("c0", self.m.resolved)                 # late never completes
        led3 = Ledger()
        c = step("gbc", self.m, led3, self.cfg, 0)[0]
        step("gbc", self.m, led3, self.cfg, 5)                   # expires the attempt
        self.assertEqual(led3.attempts[c.attempt_id].status, "expired")
        self.assertEqual(led3.record_result(c.attempt_id, True, 6, self.m), "late")
        self.assertEqual(led3.attempts[c.attempt_id].status, "late")

    def test_superseded_when_resolved_or_revised_while_pending(self):
        led = Ledger()
        c = step("gbc", self.m, led, self.cfg, 0)[0]
        self.m.add(contra(text="revised claim", rev=2))
        self.assertEqual(led.record_result(c.attempt_id, True, 1, self.m), "superseded")
        self.assertNotIn("c0", self.m.resolved)

    def test_completion_resolves_and_blocks(self):
        led = Ledger()
        c = step("gbc", self.m, led, self.cfg, 0)[0]
        self.assertEqual(led.record_result(c.attempt_id, True, 1, self.m), "completed")
        self.assertIn("c0", self.m.resolved)
        self.assertEqual(step("gbc", self.m, led, self.cfg, 50), [])

    def test_cap_suppression_backpressure_apply_to_all_generators(self):
        for g in GENERATORS[1:-1]:
            led = Ledger()
            led.suppress("c0", "owner_suppressed")
            self.assertEqual(step(g, self.m, led, self.cfg, 0), [], g)
        m = Memory()
        for i in range(10):
            m.add(contra(i))
        cfg = GenConfig(k=2, max_pending=3, ttl=50)
        for g in GENERATORS[1:-1]:
            led = Ledger()
            n = sum(len(step(g, m, led, cfg, t)) for t in range(5))
            self.assertEqual(n, 3, g)

    def test_no_future_items_or_evidence(self):
        m = Memory()
        m.add(MemoryItem("q1", "question", "t", "later", 50, stale_after=1))
        m.add(MemoryItem("f1", "failed_hypothesis", "u", "h", 0, needs_new_evidence=True))
        m.evidence_log["u"] = [30]
        for g in GENERATORS[1:-1]:
            out = step(g, m, Ledger(), GenConfig(k=5), 10)
            self.assertNotIn("q1", [c.item_id for c in out], g)          # not yet created
            if g in ("eligible_random", "gbc"):
                self.assertEqual(out, [], g)                             # evidence at 30 unseen

    def test_ticks_monotonic(self):
        led = Ledger()
        step("gbc", self.m, led, self.cfg, 5)
        with self.assertRaises(ValueError):
            step("gbc", self.m, led, self.cfg, 5)


class Runs(unittest.TestCase):
    def test_frozen_history_has_no_new_evidence(self):
        mem, _ = make_history(3, "frozen")
        self.assertTrue(all(t <= 0 for ts in mem.evidence_log.values() for t in ts))
        self.assertTrue(all(it.created_at <= 0 for it in mem.items.values()))

    def test_memory_not_mutated_by_generation_alone(self):
        mem, _ = make_history(3)
        snap = copy.deepcopy(mem.to_dict())
        led = Ledger()
        for t in range(30):
            step("gbc", mem, led, GenConfig(), t)
        self.assertEqual(mem.to_dict(), snap)

    def test_indexed_matches_full_scan_and_scans_less(self):
        for history in ("replay", "frozen"):
            for seed in range(5):
                a = run_memory("gbc", seed, history, 60)
                b = run_memory("gbc_indexed", seed, history, 60)
                self.assertEqual(a.ledger.to_dict()["attempts"], b.ledger.to_dict()["attempts"])
                self.assertLess(b.stats.scanned, a.stats.scanned)

    def test_drain_leaves_nothing_outstanding(self):
        for g in GENERATORS:
            st = run_memory(g, 4, "replay", 40)
            self.assertEqual(st.stats.outstanding_at_end, 0, g)
            self.assertEqual(st.stats.proposed, st.stats.completed + st.stats.not_useful
                             + st.stats.late + st.stats.superseded
                             + st.ledger.counts.get("attempt_expired", 0)
                             - st.ledger.counts.get("attempt_late", 0) + st.stats.late
                             - st.stats.late, g)

    def test_state_validation_and_run_binding(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "run.json")
            run_durable(p, "gbc", 1, ticks=10)
            with self.assertRaises(ValueError):
                run_durable(p, "periodic", 1, ticks=10)
            with open(p) as f:
                good = json.load(f)
            for mutate in (lambda x: x.update(version=1), lambda x: x.update(gen="x"),
                           lambda x: x["config"].update(k=9), lambda x: x.update(queue=[[1.5, {}]]),
                           lambda x: x["ledger"]["attempts"].update(
                               {"z": {**next(iter(good["ledger"]["attempts"].values())),
                                      "status": "weird"}})):
                bad = json.loads(json.dumps(good))
                mutate(bad)
                with self.assertRaises((ValueError, TypeError)):
                    RunState.from_dict(bad)
            with RunStore(p):
                with self.assertRaises(RuntimeError):
                    RunStore(p).__enter__()


class CrashRecovery(unittest.TestCase):
    def _cli(self, path, *extra):
        return subprocess.run([sys.executable, "-m", "noogenesis.gbc", path, "--seed", "5",
                               "--ticks", "30", *extra], cwd=ROOT, capture_output=True, text=True)

    def test_sigkill_resume_equals_uninterrupted(self):
        with tempfile.TemporaryDirectory() as d:
            for gen in ("gbc", "gbc_indexed", "periodic"):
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
                        if gen == "gbc_indexed":
                            # the index is rebuilt on restart, so scan-dependent diagnostics
                            # (items scanned, suppression counters) may differ; decisions may not
                            for x in (got, want_cmp):
                                x["stats"].pop("scanned")
                                x["ledger"]["counts"] = {
                                    k: v for k, v in x["ledger"]["counts"].items()
                                    if not k.startswith("suppressed_")}
                        self.assertEqual(got, want_cmp, (gen, at, mode))
                self.assertEqual([x for x in os.listdir(d) if ".tmp." in x], [])


class Cost(unittest.TestCase):
    def test_large_history_cost_budget(self):
        import time
        t0 = time.process_time()
        st = run_memory("gbc_indexed", 1, "large", 100)
        self.assertLess(time.process_time() - t0, 5.0)
        self.assertEqual(len(st.memory.items), 600)


if __name__ == "__main__":
    unittest.main()
