import unittest

from noogenesis.events import Event
from noogenesis.policies import EventDrivenPolicy, PeriodicPolicy, SaliencePolicy
from noogenesis.salience import IgnitionScheduler, SalienceConfig, SalienceScorer


def ev(i, t, type_="sig", entity="e", mag=1.0, key=""):
    return Event(id=str(i), source="t", observed_at=t, type=type_,
                 entity=entity, magnitude=mag, dedup_key=key)


def cfg(**kw):
    base = dict(type_weights={"sig": 1.0}, tau=100.0, threshold_on=3.0,
                threshold_off=1.0, cooldown=50.0, quota=100, quota_window=1000.0)
    base.update(kw)
    return SalienceConfig(**base)


class ConfigTests(unittest.TestCase):
    def test_hysteresis_required(self):
        with self.assertRaises(ValueError):
            cfg(threshold_off=3.0)


class ScorerTests(unittest.TestCase):
    def test_novelty_decreases_for_repeats_of_same_key(self):
        s = SalienceScorer(cfg())
        scores = [s.score(ev(i, i, key="same")) for i in range(3)]
        self.assertEqual(scores, [1.0, 0.5, 1 / 3])

    def test_distinct_keys_keep_full_weight(self):
        s = SalienceScorer(cfg())
        self.assertEqual([s.score(ev(i, i, key=f"k{i}")) for i in range(3)],
                         [1.0, 1.0, 1.0])

    def test_novelty_recovers_after_horizon(self):
        s = SalienceScorer(cfg(novelty_horizon=10.0))
        s.score(ev(1, 0, key="k"))
        self.assertEqual(s.score(ev(2, 20, key="k")), 1.0)

    def test_unweighted_type_scores_zero(self):
        self.assertEqual(SalienceScorer(cfg()).score(ev(1, 0, "other")), 0.0)


class SchedulerTests(unittest.TestCase):
    def test_weak_signals_integrate_to_ignition(self):
        sch = IgnitionScheduler(cfg())
        fired = [sch.feed(ev(i, i, key=f"k{i}")) for i in range(4)]
        self.assertIsNone(fired[0])
        self.assertIsNotNone(fired[2] or fired[3])

    def test_decay_prevents_ignition_when_spread_out(self):
        sch = IgnitionScheduler(cfg(tau=10.0))
        fired = [sch.feed(ev(i, i * 100, key=f"k{i}")) for i in range(10)]
        self.assertTrue(all(f is None for f in fired))

    def test_hysteresis_and_cooldown(self):
        sch = IgnitionScheduler(cfg(cooldown=0.0))
        self.assertIsNotNone(sch.feed(ev(1, 0, mag=5, key="a")))
        # still above threshold_off: not re-armed, no second ignition
        self.assertIsNone(sch.feed(ev(2, 1, mag=5, key="b")))

    def test_cooldown_blocks_even_when_rearmed(self):
        sch = IgnitionScheduler(cfg(cooldown=100.0, tau=1.0))
        self.assertIsNotNone(sch.feed(ev(1, 0, mag=5, key="a")))
        sch.feed(ev(2, 50, mag=0.0, key="b"))       # decays -> re-armed
        self.assertIsNone(sch.feed(ev(3, 60, mag=5, key="c")))
        sch.feed(ev(4, 150, mag=0.0, key="d"))
        self.assertIsNotNone(sch.feed(ev(5, 160, mag=5, key="e")))

    def test_quota_is_global_and_counted(self):
        sch = IgnitionScheduler(cfg(quota=2, cooldown=0.0))
        for i in range(5):
            sch.feed(ev(i, i, entity=f"e{i}", mag=5, key=f"k{i}"))
        self.assertEqual(len(sch.ignitions), 2)
        self.assertEqual(sch.suppressed_by_quota, 3)

    def test_safety_path_bypasses_budget(self):
        sch = IgnitionScheduler(cfg(quota=0, safety_types=frozenset({"stop"})))
        self.assertIsNone(sch.feed(ev(1, 0, "stop")))
        self.assertEqual([a.type for a in sch.alerts], ["stop"])
        self.assertEqual(sch.ignitions, [])

    def test_deterministic(self):
        stream = [ev(i, i * 3, entity=f"e{i % 3}", mag=1.2, key=f"k{i}") for i in range(60)]
        a = SaliencePolicy(cfg()).run(stream, 200)
        b = SaliencePolicy(cfg()).run(stream, 200)
        self.assertEqual(a, b)


class BaselineTests(unittest.TestCase):
    def test_periodic_picks_busiest_entity_per_interval(self):
        stream = [ev(1, 1, entity="a"), ev(2, 2, entity="b", mag=3), ev(3, 12, entity="a")]
        out = PeriodicPolicy(10.0, {"sig": 1.0}).run(stream, 20.0)
        self.assertEqual([(i.at, i.entity) for i in out], [(10.0, "b"), (20.0, "a")])

    def test_event_driven_respects_quota(self):
        stream = [ev(i, i) for i in range(10)]
        out = EventDrivenPolicy({"sig"}, quota=3, quota_window=100.0).run(stream, 10)
        self.assertEqual(len(out), 3)


if __name__ == "__main__":
    unittest.main()


class RearmRegressionTests(unittest.TestCase):
    def test_two_isolated_strong_events_both_ignite(self):
        sch = IgnitionScheduler(cfg(tau=10.0, cooldown=100.0))
        self.assertIsNotNone(sch.feed(ev(1, 0, mag=5, key="a")))
        # long quiet period: decayed far below threshold_off and past cooldown
        self.assertIsNotNone(sch.feed(ev(2, 1000, mag=5, key="b")))

    def test_continuing_burst_does_not_reignite(self):
        sch = IgnitionScheduler(cfg(tau=1000.0, cooldown=0.0))
        fired = [sch.feed(ev(i, i, mag=2, key=f"k{i}")) for i in range(10)]
        self.assertEqual(sum(f is not None for f in fired), 1)


class RulePolicyTests(unittest.TestCase):
    def test_immediate_and_distinct_count(self):
        from noogenesis.policies import RulePolicy
        p = RulePolicy({"major": 3.0, "gap": 0.0}, {"sig"}, window=60.0, count=3,
                       cooldown=0.0, quota=100, quota_window=1000.0)
        stream = [ev(1, 0, "major", "a", mag=2), ev(2, 1, "major", "a", mag=4),
                  ev(3, 2, "gap", "b", mag=1),
                  ev(4, 10, "sig", "c", key="k"), ev(5, 11, "sig", "c", key="k"),
                  ev(6, 12, "sig", "c", key="k2"), ev(7, 13, "sig", "c", key="k3")]
        out = p.run(stream, 20)
        self.assertEqual([(i.entity, i.at) for i in out], [("a", 1), ("b", 2), ("c", 13)])

    def test_rejects_bad_params(self):
        from noogenesis.policies import RulePolicy
        with self.assertRaises(ValueError):
            RulePolicy({}, {"sig"}, window=60.0, count=1, cooldown=0, quota=1, quota_window=1)
