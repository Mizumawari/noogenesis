import unittest
from dataclasses import replace

from noogenesis.selector_replay import BUDGET, POLICIES, WORLDS, fixture, new_p1, replay


class SelectorReplayTests(unittest.TestCase):
    def test_same_offers_and_budget(self):
        base = fixture(1, "stable", 42)
        self.assertEqual(base, fixture(1, "stable", 42))
        for world in WORLDS:
            history = fixture(1, world, 42)
            for a, b in zip(base, history):
                self.assertEqual((a.proposals, a.copies), (b.proposals, b.copies))
                for p in b.proposals:
                    self.assertEqual(set(p["body"]), {"rank_score", "topic"})
            for policy in POLICIES:
                with self.subTest(world=world, policy=policy):
                    r = replay(policy, history)
                    self.assertEqual(len(set(r.chosen)), BUDGET * len(history))
                    self.assertEqual(r.positives, sum(sum(b.labels.values()) for b in history))
                    self.assertLessEqual(r.hits, r.positives)

    def test_only_earlier_feedback_can_change_choices(self):
        history = fixture(2, "drift", 12)
        last = history[-1]
        changed = replace(last, labels={pid: not value for pid, value in last.labels.items()})
        for policy in POLICIES:
            with self.subTest(policy=policy):
                self.assertEqual(replay(policy, history).chosen,
                                 replay(policy, [*history[:-1], changed]).chosen)

    def test_reset_is_the_registered_selector_without_history(self):
        history = fixture(3, "stable", 40)
        cold = [p["id"] for tick, b in enumerate(history, 1)
                for p in new_p1().select(b.proposals, BUDGET, tick)]
        self.assertEqual(replay("reset", history).chosen, cold)
        self.assertNotEqual(replay("p1", history).chosen, cold)
        missing = [replace(b, copies=dict.fromkeys(b.labels, 0)) for b in history]
        unreviewed = replay("p1", missing)
        self.assertEqual(unreviewed.chosen, cold)
        self.assertEqual(unreviewed.confirmed, 0)
        self.assertGreater(unreviewed.hits, 0)
        self.assertEqual(replay("blend", missing).chosen, replay("priority", missing).chosen)

    def test_reload_and_duplicate_invariance(self):
        history = fixture(4, "drift", 50)
        once = [replace(b, copies=dict.fromkeys(b.labels, 1)) for b in history]
        twice = [replace(b, copies=dict.fromkeys(b.labels, 2)) for b in history]
        for policy in ("p1", "blend"):
            with self.subTest(policy=policy):
                self.assertEqual(replay(policy, history), replay(policy, history, reload_every=9))
                self.assertEqual(replay(policy, once).chosen, replay(policy, twice).chosen)
                delivered = replay(policy, twice)
                self.assertEqual(delivered.redelivered, len(twice) * BUDGET)
                self.assertEqual(delivered.confirmed, delivered.hits)


if __name__ == "__main__":
    unittest.main()
