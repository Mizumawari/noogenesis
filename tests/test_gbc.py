import copy
import os
import tempfile
import unittest

from noogenesis.gbc import (GENERATORS, GenConfig, Ledger, Memory, MemoryItem, make_history,
                            run_generator, step)


def contra(i=0, topic="t"):
    return MemoryItem("contradiction", topic, f"claim {i} conflicts", -1, (f"a{i}", f"b{i}"))


class MemoryTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            MemoryItem("dream", "t", "x", 0)
        with self.assertRaises(ValueError):
            MemoryItem("question", "t", "  !! ", 0)
        with self.assertRaises(ValueError):
            MemoryItem("contradiction", "t", "x", 0, ("only-one",))

    def test_duplicate_storm_collapses(self):
        m = Memory()
        for i in range(1000):
            m.add(MemoryItem("question", "t", ["Why  X?", "why x", "WHY, x!!"][i % 3], 0))
        self.assertEqual(len(m.items), 1)
        self.assertEqual(m.inserts_deduplicated, 999)


class StepTests(unittest.TestCase):
    def test_empty_memory_and_none_generator(self):
        for g in GENERATORS:
            self.assertEqual(step(g, Memory(), Ledger(), GenConfig(), 0), [])
        m = Memory()
        m.add(contra())
        self.assertEqual(step("none", m, Ledger(), GenConfig(), 0), [])

    def test_no_external_events_and_memory_not_mutated(self):
        mem, _ = make_history(3)
        snap = copy.deepcopy(mem)
        led = Ledger()
        for t in range(30):
            out = step("gbc", mem, led, GenConfig(), t)
            self.assertLessEqual(len(out), GenConfig().k)
            for c in out:
                self.assertIn(c.key, c.provenance)
        self.assertEqual(mem, snap)

    def test_ticks_must_increase(self):
        led = Ledger()
        step("gbc", Memory(), led, GenConfig(), 5)
        with self.assertRaises(ValueError):
            step("gbc", Memory(), led, GenConfig(), 5)

    def test_different_histories_give_different_candidates(self):
        def keys(seed):
            mem, _ = make_history(seed)
            led, ks = Ledger(), []
            for t in range(40):
                ks += [c.key for c in step("gbc", mem, led, GenConfig(), t)]
            return ks
        self.assertNotEqual(keys(1), keys(2))
        self.assertEqual(keys(1), keys(1))

    def test_resolved_contradiction_not_proposed(self):
        m = Memory()
        k = m.add(contra())
        m.resolve(k)
        self.assertEqual(step("gbc", m, Ledger(), GenConfig(), 0), [])

    def test_pending_cooldown_expiry_cap_and_suppression(self):
        cfg = GenConfig(k=1, cooldown=10, ttl=3, max_proposals_per_key=2)
        m = Memory()
        k = m.add(contra())
        led = Ledger()
        self.assertEqual(len(step("gbc", m, led, cfg, 0)), 1)
        self.assertEqual(step("gbc", m, led, cfg, 1), [])          # pending
        self.assertEqual(step("gbc", m, led, cfg, 4), [])          # expired, cooling down
        self.assertEqual(led.entries[k].status, "expired")
        self.assertEqual(len(step("gbc", m, led, cfg, 10)), 1)     # after cooldown
        for t in range(13, 40):
            step("gbc", m, led, cfg, t)
        self.assertEqual(led.entries[k].proposals, 2)               # cap
        self.assertGreater(led.counts["suppressed_proposal_cap"], 0)
        led2 = Ledger(suppressed={k: "owner_suppressed"})
        self.assertEqual(step("gbc", m, led2, cfg, 0), [])
        self.assertEqual(led2.counts["suppressed_suppressed"], 1)

    def test_backpressure(self):
        m = Memory()
        for i in range(10):
            m.add(contra(i))
        cfg = GenConfig(k=2, max_pending=3, ttl=50)
        led = Ledger()
        n = sum(len(step("gbc", m, led, cfg, t)) for t in range(5))
        self.assertEqual(n, 3)
        self.assertGreater(led.counts["suppressed_backpressure"], 0)

    def test_failed_hypothesis_revisit_conditions(self):
        m = Memory()
        m.evidence_log["t"] = [5]
        a = m.add(MemoryItem("failed_hypothesis", "t", "h a", 0, after_tick=3))
        b = m.add(MemoryItem("failed_hypothesis", "t", "h b", 0, needs_new_evidence=True))
        cfg = GenConfig(k=5)
        self.assertEqual(step("gbc", m, Ledger(), cfg, 2), [])
        self.assertEqual({c.key for c in step("gbc", m, Ledger(), cfg, 3)}, {a})
        self.assertEqual({c.key for c in step("gbc", m, Ledger(), cfg, 5)}, {a, b})

    def test_question_staleness(self):
        m = Memory()
        m.evidence_log["t"] = [10]
        q = m.add(MemoryItem("question", "t", "why", 0, stale_after=20))
        self.assertEqual(step("gbc", m, Ledger(), GenConfig(), 29), [])
        self.assertEqual([c.reason for c in step("gbc", m, Ledger(), GenConfig(), 30)],
                         ["question_stale"])
        self.assertEqual(step("gbc", m, Ledger(), GenConfig(), 30)[0].key, q)


class PersistenceAndRuns(unittest.TestCase):
    def test_restart_from_ledger_equals_uninterrupted(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ledger.json")
            for g in ("gbc", "priority", "periodic"):
                a, la = run_generator(g, 11, ledger_path=p, restart_every=7)
                b, lb = run_generator(g, 11)
                self.assertEqual(vars(a), vars(b))
                self.assertEqual(la.to_dict(), lb.to_dict())

    def test_reset_ledger_forgets_and_reproposes(self):
        m = Memory()
        m.add(contra())
        led = Ledger()
        step("gbc", m, led, GenConfig(), 0)
        self.assertEqual(step("gbc", m, led, GenConfig(), 1), [])
        self.assertEqual(len(step("gbc", m, Ledger(), GenConfig(), 1)), 1)

    def test_ledger_validation(self):
        d = Ledger().to_dict()
        for bad in ({**d, "version": 9}, {**d, "x": 1},
                    {**d, "entries": {"k": {"first_tick": 0, "last_tick": 0, "proposals": 1,
                                            "status": "weird"}}}):
            with self.assertRaises(ValueError):
                Ledger.from_dict(bad)

    def test_equal_budget(self):
        for g in ("periodic", "random"):
            s, _ = run_generator(g, 3, ticks=50)
            self.assertEqual(s.proposed, 100)
        for g in ("priority", "gbc"):
            s, _ = run_generator(g, 3, ticks=50)
            self.assertLessEqual(s.proposed, 100)


if __name__ == "__main__":
    unittest.main()
