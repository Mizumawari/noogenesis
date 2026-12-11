import tempfile
import unittest

from noogenesis.feedback import (POLICIES, WORLDS, keyed_outcome, make_world, run_policy,
                                 stimulus_cost)


class FeedbackExperimentTests(unittest.TestCase):
    def test_worlds_seeded_and_drift_shapes(self):
        for kind in WORLDS:
            a, fa = make_world(1, kind)
            b, fb = make_world(1, kind)
            self.assertEqual((a, fa), (b, fb))
        self.assertEqual(len({frozenset(x) for x in make_world(1, "stationary")[1]}), 1)
        sh = make_world(1, "shifting")[1]
        self.assertGreater(len({frozenset(x) for x in sh}), 5)
        gr = make_world(1, "gradual")[1]
        self.assertTrue(all(len(gr[i] & gr[i + 1]) == 4 for i in range(len(gr) - 1)))
        rc = make_world(1, "recurring")[1]
        self.assertEqual(rc[3], rc[7])
        self.assertFalse(rc[0] & rc[3])

    def test_outcomes_keyed_per_stimulus(self):
        steps, _ = make_world(2, "noisy")
        st = steps[0][0]
        self.assertEqual(keyed_outcome(2, st, "noisy"), keyed_outcome(2, st, "noisy"))
        res = [keyed_outcome(2, s, "stationary") for b in steps[:5] for s in b]
        self.assertTrue(all(not lost and delay == 0 for _, lost, delay in res))

    def test_serialization_equivalence_of_persistent_state(self):
        with tempfile.TemporaryDirectory() as d:
            disk = run_policy("C_persistent", 3, "noisy", d)
        mem = run_policy("C_persistent", 3, "noisy", None)
        self.assertEqual(disk.restarts, 9)
        self.assertEqual((disk.hits, disk.examined, disk.quarantined),
                         (mem.hits, mem.examined, mem.quarantined))

    def test_equal_budget_and_identical_inputs(self):
        rs = [run_policy(p, 5, "shifting") for p in POLICIES]
        self.assertEqual(len({r.examined for r in rs}), 1)
        self.assertEqual(len({r.important for r in rs}), 1)

    def test_noisy_world_has_no_quarantine_from_delays(self):
        r = run_policy("C_persistent", 4, "noisy")
        self.assertEqual(r.quarantined, 0)     # delays (<=10) stay inside the reorder window


    def test_costly_world_respects_cost_budget(self):
        steps, _ = make_world(6, "costly")
        costs = {stimulus_cost(6, s, "costly") for b in steps[:3] for s in b}
        self.assertEqual(costs, {1, 2, 3})
        self.assertEqual(stimulus_cost(6, steps[0][0], "stationary"), 1)
        r = run_policy("A_rule", 6, "costly")
        self.assertLessEqual(r.examined, 6 * len(steps))

    def test_censored_world_loses_outcomes_past_session_end(self):
        steps, _ = make_world(7, "censored")
        delays = [keyed_outcome(7, s, "censored")[2] for b in steps[:4] for s in b]
        self.assertGreater(max(delays), 20)


if __name__ == "__main__":
    unittest.main()
