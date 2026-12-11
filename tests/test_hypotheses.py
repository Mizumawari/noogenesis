import json
import os
import tempfile
import unittest

from noogenesis.hypotheses import (CONDITIONS, GENERATORS, Contradiction, Hypothesis, Ledger,
                                   LedgerStore, MemorySnapshot, NullResult, Observation, Search,
                                   Truth, auc, binding_for, generate, is_true, make_world, reachable,
                                   run_generator, template_stream, true_effect)

EMPTY = {"ctxA": {}, "ctxB": {}, "ctxC": {}}


def o(i, a, b, sign=1, ctx="ctxA", src="s0", st=0.9):
    return Observation(f"o{i}", a, b, sign, ctx, src, st)


def gen_all(gen, snap, k=10, compute=1000, ticks=1):
    led, srch, out = Ledger(binding_for(gen, snap, k, compute)), Search(gen, snap, 0), []
    for _ in range(ticks):
        out += generate(gen, snap, led, srch, k, compute)
    return out, led


class World(unittest.TestCase):
    def test_true_effect(self):
        self.assertEqual(true_effect({("a", "b"): 1, ("b", "c"): -1}, "a", "c"), -1)
        self.assertEqual(true_effect({("a", "b"): 1, ("b", "c"): 1, ("a", "c"): -1}, "a", "c"), 0)

    def test_seeded_conditions_and_no_truth_in_snapshot(self):
        for c in CONDITIONS:
            a, b = make_world(3, c), make_world(3, c)
            self.assertEqual(a[0].hash(), b[0].hash())
            self.assertFalse(hasattr(a[0], "graphs"))
        with self.assertRaises(ValueError):
            make_world(1, "dream")
        self.assertEqual(reachable(*make_world(3, "no_valid")), set())

    def test_confounded_world_has_noncausal_observations(self):
        snap, truth = make_world(4, "confounded")
        spurious = [x for x in snap.observations
                    if true_effect(truth.graphs[x.ctx], x.a, x.b) == 0]
        self.assertTrue(spurious)


class Templates(unittest.TestCase):
    def test_chain_candidate_carries_causal_contract(self):
        snap = MemorySnapshot((o(1, "a", "b"), o(2, "b", "c", -1)))
        (h,), _ = gen_all("bounded", snap)
        self.assertEqual(h.key, ("effect", "a", "c", -1, "ctxA"))
        for f in (h.estimand, h.evidence_type, h.alternative, h.competing_prediction,
                  h.test_protocol, h.feasibility):
            self.assertTrue(f)
        self.assertIn("randomise a", h.test_protocol)
        self.assertNotIn("hold", h.test_protocol)
        self.assertTrue(h.assumptions)
        self.assertEqual(h.provenance, ("o1", "o2"))

    def test_no_cross_context_chain_no_cycle(self):
        self.assertEqual(gen_all("bounded", MemorySnapshot((o(1, "a", "b"), o(2, "b", "c", ctx="ctxB"))))[0], [])
        self.assertEqual(gen_all("bounded", MemorySnapshot((o(1, "a", "b"), o(2, "b", "a"))))[0], [])

    def test_null_blocks_both_signs_and_rescue_claims_other_context_only(self):
        snap = MemorySnapshot((o(1, "a", "b"), o(2, "b", "c"), o(3, "a", "b", ctx="ctxB"),
                               o(4, "b", "c", -1, ctx="ctxB")),
                              nulls=(NullResult("n1", "a", "c", "ctxA"),))
        keys = [h.key for h in gen_all("bounded", snap)[0]]
        self.assertNotIn(("effect", "a", "c", 1, "ctxA"), keys)
        self.assertNotIn(("effect", "a", "c", -1, "ctxA"), keys)
        self.assertIn(("effect", "a", "c", -1, "ctxB"), keys)

    def test_rescue_and_chain_paths_are_merged(self):
        snap = MemorySnapshot((o(1, "a", "b", ctx="ctxB"), o(2, "b", "c", ctx="ctxB")),
                              nulls=(NullResult("n1", "a", "c", "ctxA"),))
        (h,), _ = gen_all("bounded", snap)
        self.assertEqual({t for t, _ in h.supports}, {"chain", "rescue"})
        self.assertIn("n1", h.provenance)

    def test_moderation_is_new_unless_tested(self):
        x = Contradiction("x1", "a", "b", "ctxA", "ctxB", ("o1", "o2"))
        obs = (o(1, "a", "b"), o(2, "a", "b", -1, "ctxB"))
        out = gen_all("moderation_only", MemorySnapshot(obs, contradictions=(x,)))[0]
        self.assertEqual([h.key[0] for h in out], ["moderation"])
        tested = MemorySnapshot(obs, contradictions=(x,), tested_moderations=(("a", "b", "ctxA", "ctxB"),))
        self.assertEqual(gen_all("moderation_only", tested)[0], [])

    def test_duplicate_storm_and_cross_tick_dedup(self):
        obs = tuple(o(i, "a", "b", src=f"s{i % 3}") for i in range(50)) + (o(99, "b", "c"),)
        out, _ = gen_all("bounded", MemorySnapshot(obs), k=5, compute=30, ticks=10)
        self.assertEqual([h.key for h in out], [("effect", "a", "c", 1, "ctxA")])

    def test_pairwise_filtered_keeps_only_same_context(self):
        snap = MemorySnapshot((o(1, "a", "b"), o(2, "b", "c", ctx="ctxB"), o(3, "b", "d")))
        out, _ = gen_all("pairwise_filtered", snap)
        self.assertTrue(all(h.key[4] == "ctxA" for h in out))
        self.assertEqual(len(out), len({h.key for h in out}))


class Runs(unittest.TestCase):
    def test_new_claims_only_and_provenance_exists(self):
        snap, _ = make_world(7, "base")
        _, _, hs = run_generator("bounded", 7, "base")
        self.assertTrue(hs)
        self.assertFalse([h for h in hs if snap.known(h.key)])
        self.assertTrue(all(set(h.provenance) <= snap.ids() for h in hs))

    def test_retrieval_never_new_none_silent_no_valid_zero_true(self):
        self.assertEqual(run_generator("retrieval", 4, "base")[0].new_true, 0)
        self.assertEqual(run_generator("none", 4, "base")[0].proposed, 0)
        for s in range(5):
            self.assertEqual(run_generator("bounded", s, "no_valid")[0].new_true, 0)

    def test_budgets_and_work_counted(self):
        for g in GENERATORS:
            st, led, _ = run_generator(g, 4, "base", ticks=10, k=2, compute=15)
            self.assertLessEqual(st.proposed, 20)
            self.assertLessEqual(led.examined, 150)
            if g != "none" and led.examined:
                self.assertGreaterEqual(led.work, led.examined)

    def test_reload_equals_continuous_reset_forgets_history_swap(self):
        with tempfile.TemporaryDirectory() as d:
            for g in ("bounded", "pairwise", "two_hop"):
                p = os.path.join(d, f"{g}.json")
                a = run_generator(g, 9, "base", ledger_path=p, reload_every=3)
                b = run_generator(g, 9, "base")
                self.assertEqual([h.key for h in a[2]], [h.key for h in b[2]], g)
                self.assertEqual((a[0].new_true, a[0].new_false), (b[0].new_true, b[0].new_false))
        snap, _ = make_world(9, "base")
        first, _ = gen_all("bounded", snap, k=2)
        again, _ = gen_all("bounded", snap, k=2)                 # fresh ledger: same first picks
        self.assertEqual([h.key for h in first], [h.key for h in again])
        self.assertNotEqual([h.key for h in run_generator("bounded", 1, "base")[2]],
                            [h.key for h in run_generator("bounded", 2, "base")[2]])

    def test_ledger_binding_validation_and_lock(self):
        snap, _ = make_world(2, "base")
        bind = binding_for("bounded", snap, 2, 20)
        led = Ledger(bind)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "l.json")
            with LedgerStore(p) as s:
                s.save(led)
                self.assertEqual(s.load(bind).to_dict(), led.to_dict())
                with self.assertRaises(ValueError):
                    s.load(binding_for("pairwise", snap, 2, 20))
                with self.assertRaises(RuntimeError):
                    LedgerStore(p).__enter__()
            with open(p) as f:
                good = json.load(f)
            for mut in (lambda x: x.update(version=1), lambda x: x.update(cursor=-1),
                        lambda x: x.update(extra=1), lambda x: x.update(pool=[{}])):
                bad = json.loads(json.dumps(good))
                mut(bad)
                with self.assertRaises((ValueError, TypeError, KeyError)):
                    Ledger.from_dict(bad, bind)

    def test_auc(self):
        self.assertEqual(auc([[0.9, True], [0.1, False]]), 1.0)
        self.assertIsNone(auc([[0.9, True]]))

    def test_moderation_truth_uses_total_effect(self):
        t = Truth({"ctxA": {("a", "b"): 1}, "ctxB": {("a", "b"): -1}, "ctxC": {}})
        h = next(x for x in template_stream(MemorySnapshot(
            (o(1, "a", "b"), o(2, "a", "b", -1, "ctxB")),
            contradictions=(Contradiction("x", "a", "b", "ctxA", "ctxB", ("o1", "o2")),))) if x)
        self.assertTrue(is_true(h, t))


if __name__ == "__main__":
    unittest.main()
