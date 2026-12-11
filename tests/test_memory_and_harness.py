import contextlib
import io
import random
import unittest

from noogenesis import recombination
from noogenesis.evaluate import preprocess, safety_recall, score
from noogenesis.experiments import main, run_salience
from noogenesis.memory import BoundedQueue, MemoryRecord, MemoryStore
from noogenesis.salience import Alert, Ignition
from noogenesis.synthetic import FixtureConfig, Incident, generate


def rec(i, *tags, kind="episodic"):
    return MemoryRecord(i, frozenset(tags), kind=kind)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore([rec("a", "x", "y"), rec("b", "y", "z"),
                                  rec("c", "z", "w"), rec("d", "q")])

    def test_duplicate_id_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add(rec("a", "x"))

    def test_query_ranks_by_overlap(self):
        self.assertEqual([r.id for r in self.store.query(frozenset({"x", "y"}), 3)],
                         ["a", "b"])

    def test_associative_reaches_neighbours_not_isolated(self):
        got = {r.id for r in self.store.associative(frozenset({"x"}), 4,
                                                     random.Random(0), hops=2)}
        self.assertIn("a", got)
        self.assertNotIn("d", got)

    def test_habituation_lowers_reuse(self):
        store = MemoryStore([rec("a", "x"), rec("b", "x")], habituation=0.9)
        rng = random.Random(1)
        firsts = [store.associative(frozenset({"x"}), 1, rng)[0].id for _ in range(6)]
        self.assertEqual(len(set(firsts)), 2)      # alternates rather than sticking


class QueueTests(unittest.TestCase):
    def test_capacity_eviction_and_rejection(self):
        q = BoundedQueue(capacity=2, ttl=100.0)
        self.assertTrue(q.push("lo", 1.0, 0))
        self.assertTrue(q.push("mid", 2.0, 0))
        self.assertTrue(q.push("hi", 3.0, 0))      # evicts "lo"
        self.assertFalse(q.push("lower", 0.5, 0))
        self.assertEqual((q.evicted, q.rejected), (1, 1))
        self.assertEqual([q.pop(1), q.pop(1), q.pop(1)], ["hi", "mid", None])

    def test_expiry(self):
        q = BoundedQueue(capacity=5, ttl=10.0)
        q.push("old", 5.0, 0)
        q.push("new", 1.0, 8)
        self.assertEqual(q.pop(12), "new")
        self.assertEqual(q.expired, 1)


class HarnessTests(unittest.TestCase):
    def test_fixture_is_seeded(self):
        a, ia = generate(3)
        b, ib = generate(3)
        self.assertEqual(a, b)
        self.assertEqual(ia, ib)
        self.assertNotEqual(generate(4)[0], a)

    def test_fixture_has_all_incident_kinds(self):
        _, inc = generate(0)
        self.assertEqual({i.kind for i in inc},
                         {"strong", "weak_cluster", "gap", "safety"})

    def test_gap_incidents_never_overlap_on_one_entity(self):
        cfg = FixtureConfig()
        for seed in range(30):
            _, inc = generate(seed, cfg)
            gaps = sorted((i.entity, i.start) for i in inc if i.kind == "gap")
            for (e1, s1), (e2, s2) in zip(gaps, gaps[1:]):
                if e1 == e2:
                    self.assertGreater(s2 - s1, cfg.gap_length)

    def test_preprocess_injects_gaps_and_drops_heartbeats(self):
        cfg = FixtureConfig()
        raw, inc = generate(0, cfg)
        out = preprocess(raw, cfg.heartbeat_interval, dedup_window=60.0)
        self.assertFalse(any(e.type == "heartbeat" for e in out))
        gap_entities = {i.entity for i in inc if i.kind == "gap"}
        self.assertTrue(gap_entities <= {e.entity for e in out if e.type == "data_gap"})

    def test_scoring(self):
        inc = [Incident("i1", "strong", "a", 100.0, 50.0)]
        ign = [Ignition(120.0, "a", (), 0), Ignition(130.0, "a", (), 0),
               Ignition(120.0, "b", (), 0)]
        s = score("p", ign, inc)
        self.assertEqual((s.calls, s.true_calls), (3, 2))
        self.assertEqual(s.recall, 1.0)
        self.assertEqual(s.latencies, [20.0])

    def test_safety_recall(self):
        inc = [Incident("s", "safety", "a", 10.0, 5.0)]
        self.assertEqual(safety_recall([Alert(12.0, "a", "x", "stop")], inc), 1.0)
        self.assertEqual(safety_recall([], inc), 0.0)

    def test_salience_run_shape(self):
        r = run_salience(2)
        self.assertIn("C_salience", r["policies"])
        self.assertEqual(r["policies"]["C_salience"]["safety_alert_recall"], 1.0)

    def test_cli_runs(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["recombination", "--seeds", "1"]), 0)
        self.assertIn("associative", out.getvalue())


class RecombinationTests(unittest.TestCase):
    def test_modes_are_deterministic(self):
        for mode in recombination.MODES:
            a = recombination.run(recombination.make_world(0), mode, 50, 0)
            b = recombination.run(recombination.make_world(0), mode, 50, 0)
            self.assertEqual(a, b)

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            recombination.run(recombination.make_world(0), "magic", 1, 0)


if __name__ == "__main__":
    unittest.main()
