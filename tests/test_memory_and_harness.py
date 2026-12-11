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

    def test_safety_events_bypass_dedup(self):
        from noogenesis.events import Event
        mk = lambda i, t, arr=None: Event(id=i, source="s", observed_at=t, ingested_at=arr,
                                          type="safety_violation", entity="a", dedup_key="safety:a")
        st = {}
        out = preprocess([mk("s1", 10.0), mk("s2", 20.0), mk("s2", 20.0, 21.0)], 30.0, 60.0,
                         end=30.0, stats=st)
        self.assertEqual([e.id for e in out if e.type == "safety_violation"], ["s1", "s2"])
        self.assertEqual(st["safety_repeats"], 1)

    def test_terminal_outage_and_reorder_and_ttl(self):
        from noogenesis.events import Event
        hb = lambda i, t: Event(id=i, source="hb", observed_at=t, type="heartbeat", entity="a")
        stale = Event(id="old", source="s", observed_at=0.0, ingested_at=100.0, ttl=5.0,
                      type="minor_anomaly", entity="a")
        st = {}
        out = preprocess([hb("h2", 30.0), hb("h1", 0.0), stale], 30.0, 60.0,
                         end=1000.0, expected=[("hb", "b")], stats=st)
        gaps = sorted(((e.entity, e.arrival) for e in out if e.type == "data_gap"), key=lambda g: g[1])
        self.assertEqual([g[0] for g in gaps], ["b", "a"])     # never-started b, then a
        self.assertEqual((st["reordered"], st["stale_dropped"]), (1, 1))
        self.assertFalse(any(e.id == "old" for e in out))

    def test_redundant_calls_counted(self):
        inc = [Incident("i1", "strong", "a", 100.0, 50.0)]
        ign = [Ignition(110.0, "a", (), 0), Ignition(120.0, "a", (), 0)]
        s = score("p", ign, inc)
        self.assertEqual((s.true_calls, s.redundant_calls, s.detections), (2, 1, 1))
        self.assertEqual(s.detections_per_call, 0.5)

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


class SecondPassTests(unittest.TestCase):
    def _safety(self, i, src, t, **kw):
        from noogenesis.events import Event
        return Event(id=i, source=src, observed_at=t, type="safety_violation",
                     entity="a", dedup_key="safety:a", **kw)

    def test_safety_ids_are_scoped_by_source(self):
        st = {}
        out = preprocess([self._safety("x", "p1", 1.0), self._safety("x", "p2", 2.0),
                          self._safety("x", "p1", 1.0, ingested_at=3.0)], 30.0, 60.0,
                         end=10.0, stats=st)
        got = [(e.source, e.id) for e in out if e.type == "safety_violation"]
        self.assertEqual(got, [("p1", "x"), ("p2", "x")])
        self.assertEqual(st["safety_repeats"], 1)

    def test_stale_safety_is_delivered_and_counted(self):
        st = {}
        e = self._safety("s", "p", 0.0, ingested_at=100.0, ttl=5.0)
        out = preprocess([e], 30.0, 60.0, end=200.0, stats=st)
        delivered = [x for x in out if x.type == "safety_violation"]
        self.assertEqual(len(delivered), 1)
        self.assertIn("stale", delivered[0].tags)
        self.assertEqual(st["safety_stale"], 1)

    def test_replay_bounds_validated_and_applied(self):
        from noogenesis.events import Event
        for bad in (dict(tick=0), dict(tick=-1), dict(tick=float("nan")),
                    dict(start=float("inf")), dict(end=-5.0, start=0.0)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    preprocess([], 30.0, 60.0, **bad)
        mk = lambda i, t: Event(id=i, source="s", observed_at=t, type="minor_anomaly",
                                entity="a", dedup_key=i)
        st = {}
        out = preprocess([mk("pre", 5.0), mk("in", 50.0), mk("post", 500.0)], 30.0, 1.0,
                         start=10.0, end=100.0, stats=st)
        self.assertEqual([e.id for e in out if e.type == "minor_anomaly"], ["in"])
        self.assertEqual((st["before_start"], st["after_end"]), (1, 1))

    def test_dedup_and_scorer_retention_is_bounded(self):
        from noogenesis.events import Deduplicator, Event
        from noogenesis.salience import SalienceConfig, SalienceScorer
        d = Deduplicator(10.0)
        s = SalienceScorer(SalienceConfig(type_weights={"x": 1.0}, novelty_horizon=10.0))
        for i in range(5000):
            e = Event(id=str(i), source="s", observed_at=i * 100.0, type="x",
                      entity="a", dedup_key=f"k{i}")
            d.accept(e)
            s.score(e)
        self.assertLess(len(d), Deduplicator.PRUNE_EVERY + 1)
        self.assertLess(len(s), SalienceScorer.PRUNE_EVERY + 1)
        self.assertGreater(d.evicted, 0)


class ThirdPassTests(unittest.TestCase):
    def test_replay_must_progress(self):
        with self.assertRaises(ValueError):
            preprocess([], 30.0, 60.0, start=1e18, tick=1.0)          # tick lost in rounding
        with self.assertRaises(ValueError):
            preprocess([], 30.0, 60.0, tick=1e-9, end=1e6)            # too many ticks
        for bad in (1.0, 0.5, float("nan")):
            with self.assertRaises(ValueError):
                preprocess([], 30.0, 60.0, gap_tolerance=bad)

    def test_safety_alert_keeps_provenance_and_conflicts_are_reported(self):
        from noogenesis.events import Event
        from noogenesis.experiments import salience_config
        from noogenesis.policies import SaliencePolicy
        mk = lambda mag, **kw: Event(id="x", source="p1", observed_at=1.0, type="safety_violation",
                                     entity="a", magnitude=mag, sensitivity="restricted", **kw)
        st = {}
        out = preprocess([mk(1.0), mk(1.0), mk(2.0)], 30.0, 60.0, end=10.0, stats=st)
        self.assertEqual((st["safety_repeats"], st["safety_conflicts"]), (1, 1))
        c = SaliencePolicy(salience_config())
        c.run(out, 10.0)
        self.assertEqual(len(c.alerts), 2)
        a = c.alerts[1]
        self.assertEqual((a.source, a.sensitivity), ("p1", "restricted"))
        self.assertIn("conflict", a.tags)

    def test_expected_stream_classification(self):
        from noogenesis.events import MissingDataDetector
        m = MissingDataDetector(10.0, expected=[("secret-feed", "a", "restricted"), ("hb", "b")])
        gaps = {g.entity: g for g in m.tick(100.0)}
        self.assertEqual(gaps["a"].sensitivity, "restricted")
        self.assertEqual(gaps["b"].sensitivity, "public")
        with self.assertRaises(ValueError):
            MissingDataDetector(10.0, expected=[("hb", "a", "secret")])
