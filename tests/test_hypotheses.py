import os
import tempfile
import unittest

from noogenesis.hypotheses import (CONDITIONS, GENERATORS, Contradiction, Failed, Ledger, Observation,
                                   World, adjudicate, bounded_pairs, generate, make_world,
                                   opportunities, run_generator, true_effect)


def tiny(observations, failed=(), contradictions=(), graphs=None):
    return World(graphs or {"ctxA": {}, "ctxB": {}, "ctxC": {}}, list(observations),
                 list(failed), list(contradictions))


def o(i, a, b, sign=1, ctx="ctxA", src="s0", st=0.9):
    return Observation(f"o{i}", a, b, sign, ctx, src, st)


class WorldTests(unittest.TestCase):
    def test_true_effect(self):
        g = {("a", "b"): 1, ("b", "c"): -1, ("a", "c"): -1}
        self.assertEqual(true_effect(g, "a", "c"), -1)
        self.assertEqual(true_effect(g, "c", "a"), 0)
        self.assertEqual(true_effect({("a", "b"): 1, ("b", "c"): 1, ("a", "c"): -1}, "a", "c"), 0)  # paths cancel

    def test_seeded_and_conditions(self):
        for c in CONDITIONS:
            a, b = make_world(3, c), make_world(3, c)
            self.assertEqual(a.observations, b.observations)
        self.assertEqual(opportunities(make_world(3, "no_valid")), 0)
        with self.assertRaises(ValueError):
            make_world(1, "dream")


class BoundedTemplates(unittest.TestCase):
    def test_chain_is_new_typed_and_has_test_alternative_provenance(self):
        w = tiny([o(1, "a", "b"), o(2, "b", "c", -1)])
        hs = list(bounded_pairs(w))
        self.assertEqual([h.key for h in hs], [("effect", "a", "c", -1, "ctxA")])
        h = hs[0]
        self.assertTrue(h.alternative and h.discriminator)
        self.assertEqual(h.provenance, ("o1", "o2"))
        self.assertTrue(0 <= h.confidence <= 1)

    def test_no_chain_across_contexts_and_no_cycles(self):
        self.assertEqual(list(bounded_pairs(tiny([o(1, "a", "b"), o(2, "b", "c", ctx="ctxB")]))), [])
        self.assertEqual(list(bounded_pairs(tiny([o(1, "a", "b"), o(2, "b", "a")]))), [])

    def test_rescue_only_in_other_context_and_failed_not_reproposed(self):
        w = tiny([o(1, "a", "b", ctx="ctxB"), o(2, "b", "c", ctx="ctxB"),
                  o(3, "a", "b"), o(4, "b", "c")], failed=[Failed("f1", "a", "c", 1, "ctxA")])
        led = Ledger()
        keys = [h.key for h in generate("bounded", w, led, 10, 100, 0)]
        self.assertNotIn(("effect", "a", "c", 1, "ctxA"), keys)       # known failure
        self.assertIn(("effect", "a", "c", 1, "ctxB"), keys)

    def test_moderation_from_contradiction_and_removed_when_resolved(self):
        x = Contradiction("x1", "a", "b", "ctxA", "ctxB", ("o1", "o2"))
        obs = [o(1, "a", "b"), o(2, "a", "b", -1, "ctxB")]
        self.assertIn("moderation", [h.template for h in bounded_pairs(tiny(obs, contradictions=[x]))])
        self.assertNotIn("moderation", [h.template for h in bounded_pairs(tiny(obs))])

    def test_duplicate_storm_and_cross_tick_dedup(self):
        obs = [o(i, "a", "b", src=f"s{i % 3}") for i in range(50)] + [o(99, "b", "c")]
        w = tiny(obs)
        led = Ledger()
        out = []
        for _ in range(10):
            out += generate("bounded", w, led, 5, 30, 0)
        self.assertEqual([h.key for h in out], [("effect", "a", "c", 1, "ctxA")])

    def test_nothing_from_memory_is_reproposed(self):
        w = make_world(7, "base")
        mem = w.memory_keys()
        _, _, hs = run_generator("bounded", 7, "base")
        self.assertTrue(hs)
        self.assertFalse([h for h in hs if h.key in mem])
        self.assertEqual(len({h.key for h in hs}), len(hs))
        ids = {x.id for x in w.observations} | {f.id for f in w.failed} | {c.id for c in w.contradictions}
        self.assertTrue(all(set(h.provenance) <= ids for h in hs))


class RunsAndControls(unittest.TestCase):
    def test_retrieval_never_new_and_none_proposes_nothing(self):
        st, _, _ = run_generator("retrieval", 4, "base")
        self.assertEqual((st.useful, st.false), (0, 0))
        self.assertEqual(run_generator("none", 4, "base")[0].proposed, 0)

    def test_budgets(self):
        for g in GENERATORS:
            st, led, _ = run_generator(g, 4, "base", ticks=10, k=2, compute=15)
            self.assertLessEqual(st.proposed, 20)
            self.assertLessEqual(led.examined, 150)

    def test_no_valid_combination(self):
        for s in range(5):
            st, _, _ = run_generator("bounded", s, "no_valid")
            self.assertEqual(st.useful, 0)

    def test_restart_equals_continuous_and_reset_forgets(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ledger.json")
            for g in ("bounded", "pairwise"):
                a = run_generator(g, 9, "base", ledger_path=p, restart_every=3)
                b = run_generator(g, 9, "base")
                self.assertEqual(vars(a[0]), vars(b[0]))
                self.assertEqual([h.key for h in a[2]], [h.key for h in b[2]])
        w = make_world(9, "base")
        led = Ledger()
        first = generate("bounded", w, led, 2, 100, 0)
        again = generate("bounded", w, Ledger(), 2, 100, 0)       # reset ledger
        self.assertEqual([h.key for h in first], [h.key for h in again])
        self.assertNotEqual([h.key for h in generate("bounded", w, led, 2, 100, 0)],
                            [h.key for h in first])

    def test_history_swap_changes_candidates(self):
        a = [h.key for h in run_generator("bounded", 1, "base")[2]]
        b = [h.key for h in run_generator("bounded", 2, "base")[2]]
        self.assertNotEqual(a, b)

    def test_adjudicator_marks_repeats_not_new(self):
        w = tiny([o(1, "a", "b"), o(2, "b", "c")],
                 graphs={"ctxA": {("a", "b"): 1, ("b", "c"): 1}, "ctxB": {}, "ctxC": {}})
        h = next(bounded_pairs(w))
        self.assertEqual(adjudicate(h, w, set()), "useful")
        self.assertEqual(adjudicate(h, w, {h.key}), "not_new")


if __name__ == "__main__":
    unittest.main()
