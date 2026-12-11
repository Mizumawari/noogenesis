import os
import tempfile
import unittest

from noogenesis.feedback import POLICIES, make_world, run_policy
from noogenesis.interest import InterestState, Outcome


def oc(topic, at, result, disposition="processed"):
    return Outcome(origin=("w", f"{topic}{at}"), topic=topic, at=at,
                   disposition=disposition, result=result)


class InterestTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            oc("t", 0, "maybe")
        with self.assertRaises(ValueError):
            oc("t", 0, "confirmed", disposition="lost")
        with self.assertRaises(ValueError):
            Outcome(origin=("w",), topic="t", at=0, disposition="processed")

    def test_update_decay_and_open_questions(self):
        s = InterestState("a", half_life=10)
        s.apply(oc("x", 0, "confirmed"))
        self.assertAlmostEqual(s.weight("x", 0), 1.0)
        self.assertAlmostEqual(s.weight("x", 10), 0.5)
        self.assertEqual(s.open_questions(0), ["x"])
        s.apply(oc("x", 10, "refuted"))
        self.assertAlmostEqual(s.weight("x", 10), 0.0)
        self.assertEqual(s.open_questions(10), [])
        s.apply(oc("y", 0, "confirmed", disposition="expired"))   # not processed: no update
        self.assertEqual(s.weight("y", 0), 0.0)

    def test_bounded_topics(self):
        s = InterestState("a", max_topics=5)
        for i in range(20):
            s.apply(oc(f"t{i}", i, "confirmed"))
        self.assertEqual(len(s.topics), 5)

    def test_save_load_roundtrip_and_version(self):
        s = InterestState("a")
        s.apply(oc("x", 3, "confirmed"))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            s.save(p)
            self.assertEqual(InterestState.load(p).to_dict(), s.to_dict())
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
        bad = s.to_dict()
        bad["version"] = 99
        with self.assertRaises(ValueError):
            InterestState.from_dict(bad)


class FeedbackExperimentTests(unittest.TestCase):
    def test_world_is_seeded_and_shifting_changes_fruitful_sets(self):
        a, fa = make_world(1, False)
        b, fb = make_world(1, False)
        self.assertEqual(a, b)
        self.assertEqual(len({frozenset(x) for x in fa}), 1)
        _, fs = make_world(1, True)
        self.assertGreater(len({frozenset(x) for x in fs}), 1)

    def test_restart_equivalence_of_persistent_state(self):
        with tempfile.TemporaryDirectory() as d:
            disk = run_policy("C_persistent", 3, False, d, persist_to_disk=True)
        mem = run_policy("C_persistent", 3, False, None, persist_to_disk=False)
        self.assertEqual(disk.restarts, 9)
        self.assertEqual((disk.hits, disk.examined), (mem.hits, mem.examined))

    def test_equal_budget_and_identical_inputs(self):
        rs = [run_policy(p, 5, False) for p in POLICIES]
        self.assertEqual(len({r.examined for r in rs}), 1)
        self.assertEqual(len({r.important for r in rs}), 1)


if __name__ == "__main__":
    unittest.main()
